import { bannerFields, briefingTypes, validBriefing } from './a2ui-briefing.js';
import type { GoalSurfaceProgress } from './adapters/loopx/goal-progress.js';
import { createHash, randomUUID } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import {
  validTreeComponent, type GoalSurfaceAcceptanceTree, type GoalSurfaceMountedVerifyTree,
} from './a2ui-verify-tree.js';
export type { GoalSurfaceAcceptanceTree, GoalSurfaceMountedVerifyTree } from './a2ui-verify-tree.js';

export const A2UI_VERSION = 'a2ui/0.9' as const;
export const A2UI_CATALOG_ID = 'loopx-workbench-v0' as const;

export type A2UIVersion = typeof A2UI_VERSION;
export type A2UICatalogId = typeof A2UI_CATALOG_ID;

export const A2UI_COMPONENT_TYPES = [
  'Stack',
  'Grid',
  'Section',
  'StatusBanner',
  'Callout',
  'MetricCard',
  'TrendChart',
  'EvidenceList',
  'SolutionCompare',
  'VisualBeforeAfter',
  'DiffPreview',
  'Checklist',
  'DataTable',
  'HypothesisTree',
  'MemoryList',
  'AcceptanceTreeCard',
  'VerifyTreeExplorer',
  'DeliveryChecks',
  ...briefingTypes,
  'ActionBar',
] as const;

export type A2UIComponentType = (typeof A2UI_COMPONENT_TYPES)[number];

export const GOAL_SURFACE_STAGES = ['explore', 'decide', 'review', 'watch'] as const;
export type GoalSurfaceStage = (typeof GOAL_SURFACE_STAGES)[number];

export const ALLOWED_SURFACE_ACTION_IDS = [
  'advance_stage',
  'run_probe',
  'select_solution',
  'dismiss_cycle',
  'start_build',
  'toggle_checklist',
  'refresh_reflect',
  'pause_loop',
  'resume_loop',
  'reset_surface',
  'regenerate_surface',
] as const;

export type AllowedSurfaceActionId = (typeof ALLOWED_SURFACE_ACTION_IDS)[number];

export type TelemetryFreshness = 'fresh' | 'stale' | 'unavailable';
export type MetricDirection = 'higher_is_better' | 'lower_is_better';
export type EvidenceSeverity = 'high' | 'medium' | 'low';
export type SolutionRisk = 'low' | 'medium' | 'high';
export type ReflectionVerdictKind = 'improved' | 'neutral' | 'regressed' | 'inconclusive';

export interface A2UIAction {
  label: string;
  actionId: AllowedSurfaceActionId;
  style?: 'primary' | 'positive' | 'secondary';
}

export interface A2UIComponent {
  id: string;
  type: A2UIComponentType;
  children?: string[];
  actions?: A2UIAction[];
  [prop: string]: unknown;
}

export interface A2UISurfaceSpec {
  version: A2UIVersion;
  catalogId?: A2UICatalogId;
  surfaceId?: string;
  rootId: string;
  components: A2UIComponent[];
  [prop: string]: unknown;
}

export interface GoalMetric {
  label: string;
  current: number | null;
  after?: number | null;
  unit: string;
  target: number | null;
  direction: MetricDirection;
  delta?: string;
  afterDelta?: string;
  reason?: string;
  freshness: TelemetryFreshness;
  history: number[];
  watchHistory?: number[];
  observedAt?: string;
  /** Current reflection lineage, qualified by the canonical product-loop owner. */
  watch?: {
    cycleId: string;
    beforeValue: number | null;
    afterValue: number | null;
    verdict: ReflectionVerdictKind;
    freshness: TelemetryFreshness;
    observedAt?: string;
  };
}

export interface GoalEvidence {
  id?: string;
  source: string;
  severity: EvidenceSeverity;
  title: string;
  detail: string;
  observedAt?: string;
  url?: string;
}

export interface GoalSolution {
  id: string;
  title: string;
  summary: string;
  risk: SolutionRisk;
  scope: string;
  recommended?: boolean;
  tradeoffs: string[];
  visualPreviewPath?: string;
}

export type GoalVisualStatus = 'captured' | 'partial' | 'failed' | 'unavailable' | 'readonly';

export interface GoalVisual {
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
  beforeImageUrl?: string;
  afterImageUrl?: string;
  status?: GoalVisualStatus;
  degradedReason?: string;
  route?: string;
  viewport?: string;
  theme?: 'light' | 'dark';
  fixtureLabel?: string;
  beforeRevision?: string;
  afterRevision?: string;
  beforeCapturedAt?: string;
  afterCapturedAt?: string;
  reproduceHint?: string;
}

export interface GoalPrLine {
  t: 'hunk' | 'add' | 'del' | 'ctx';
  s: string;
}

export interface GoalPr {
  number?: number;
  url?: string;
  branch: string;
  stats: string;
  testReport: string;
  testStatus?: 'passed' | 'failed' | 'untested';
  lines: GoalPrLine[];
}

export interface GoalChecklistItem {
  id: string;
  text: string;
  owner: string;
  done: boolean;
}

export interface GoalHypothesis {
  id: string;
  status: 'supported' | 'testing' | 'refuted';
  title: string;
  note: string;
}

export interface GoalTableRow {
  cells: string[];
  hl?: boolean;
}

export interface GoalTable {
  headers: string[];
  rows: GoalTableRow[];
}

export interface GoalMemory {
  id?: string;
  verdict: ReflectionVerdictKind;
  text: string;
  createdAt?: string;
}

export interface GoalLoopRef {
  id: string;
  template: string;
  autonomyMode: string;
  state: string;
  cycleId: string | null;
  cycleStage: string | null;
}

export interface GoalSurfaceGovernance {
  owner: 'workbench_local_budget';
  hourlyUsed: number;
  hourlyLimit: number;
  minIntervalMs: number;
  reactiveAuthorized: boolean;
  authorizedPair: { agent: string; model: string } | null;
}

/** The authoritative, backend-owned model every `$bind` pointer addresses. */
export interface GoalSurfaceDataModel extends GoalSurfaceProgress {
  goal: {
    id: string;
    title: string;
    sinceDelta: string;
    stage: GoalSurfaceStage;
    kind: string;
    status?: string;
    recommendedAction?: string;
    todoProgress?: string;
  };
  metric: GoalMetric;
  secondaryMetric?: GoalMetric;
  evidence: GoalEvidence[];
  selectedSolutionId: string | null;
  solutions: GoalSolution[];
  visual?: GoalVisual;
  pr?: GoalPr;
  checklist: GoalChecklistItem[];
  hypotheses: GoalHypothesis[];
  table?: GoalTable;
  memory: GoalMemory[];
  loop: GoalLoopRef | null;
  readonly acceptanceTree?: GoalSurfaceAcceptanceTree | null;
  readonly mountedVerifyTree?: GoalSurfaceMountedVerifyTree | null;
}

/** Bound readings and timestamps can change without requiring a different layout. */
export function computeSurfaceStateHash(stage: GoalSurfaceStage, data: GoalSurfaceDataModel): string {
  const severity = { high: 0, medium: 0, low: 0 };
  for (const item of data.evidence) severity[item.severity]++;
  return createHash('sha256').update(JSON.stringify({
    stage, kind: data.goal.kind, phase: data.loop?.cycleStage, state: data.loop?.state,
    treeRevision: data.acceptanceTree?.revision,
    ownerGate: data.acceptanceTree?.pendingOwnerGate?.gateId,
    milestone: data.acceptanceTree?.milestoneStatus,
    externalPacks: data.mountedVerifyTree?.totalExternalPacks,
    delivery: data.executionTasks && [data.executionTasks.failed > 0, data.executionTasks.awaitingReview > 0, data.executionTasks.running > 0],
    severity, solutions: data.solutions.length, selected: data.selectedSolutionId,
    secondary: !!data.secondaryMetric, watch: !!data.metric.watch,
    visual: !!data.visual, pr: !!data.pr, table: !!data.table,
    checklist: !!data.checklist.length, hypotheses: !!data.hypotheses.length, memory: !!data.memory.length,
  })).digest('hex').slice(0, 16);
}

export type A2UIValidationResult =
  | { ok: true; errors: [] }
  | { ok: false; errors: string[]; error: string };

const MAX_COMPONENTS = 128;
const MAX_DEPTH = 12;
const MAX_EXPANDED_NODES = 4096;
const MAX_NESTED_OBJECT_DEPTH = 64;
const FORBIDDEN_KEYS = new Set(['__proto__', 'constructor', 'prototype']);
const COMPONENT_TYPES = new Set<string>(A2UI_COMPONENT_TYPES);
const ACTION_IDS = new Set<string>(ALLOWED_SURFACE_ACTION_IDS);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isNonEmptyString(value: unknown): value is string {
  return typeof value === 'string' && value.trim().length > 0;
}

function stringFields(value: unknown, keys: string[]): value is Record<string, unknown> {
  return isRecord(value) && !Object.hasOwn(value, '$bind')
    && keys.every(key => typeof value[key] === 'string');
}

function optionalString(value: Record<string, unknown>, key: string, nullable = true): boolean {
  return value[key] === undefined || typeof value[key] === 'string' || (nullable && value[key] === null);
}

function optionalBoolean(value: Record<string, unknown>, key: string): boolean {
  return value[key] === undefined || typeof value[key] === 'boolean';
}

function arrayOf(value: unknown, check: (item: unknown) => boolean): boolean {
  return Array.isArray(value) && value.every(check);
}

const stringArray = (value: unknown): boolean => arrayOf(value, item => typeof item === 'string');
const binding = (value: unknown): boolean =>
  isRecord(value) && Object.keys(value).length === 1 && isSafeJsonPointer(value.$bind);

const text = (v: unknown) => typeof v === 'string';
const optionalText = (v: unknown) => v === null || text(v);
const reading = (v: unknown) => v === null || Number.isFinite(v);
const history = (v: unknown) => arrayOf(v, reading);
const direction = (v: unknown) => v === 'higher_is_better' || v === 'lower_is_better';
const freshness = (v: unknown) => v === 'fresh' || v === 'stale' || v === 'unavailable';
const literalFields: Record<string, Record<string, (value: unknown) => boolean>> = {
  Grid: { columns: v => v === 1 || v === 2 || v === 3 },
  Section: { title: text, open: v => typeof v === 'boolean' },
  StatusBanner: bannerFields, Callout: bannerFields,
  MetricCard: { label: text, value: binding, unit: text, target: reading, direction, delta: optionalText,
    freshness, sparkline: history, observedAt: optionalText, note: optionalText },
  TrendChart: { title: text, points: history, target: reading, unit: text, direction, freshness, note: optionalText },
  EvidenceList: { title: text }, SolutionCompare: { title: text, selectedId: optionalText },
  VisualBeforeAfter: { title: text }, Checklist: { title: text }, DataTable: { title: text },
  HypothesisTree: { title: text }, MemoryList: { title: text }, ActionBar: { hint: optionalText },
};

/** Rich fields bind as a whole; a literal must satisfy every nested catalog field. */
function validRichLiteral(type: string, value: unknown): boolean {
  switch (type) {
    case 'EvidenceList':
      return arrayOf(value, item => stringFields(item, ['source', 'severity', 'title', 'detail'])
        && ['high', 'medium', 'low'].includes(item.severity as string)
        && optionalString(item, 'id', false) && optionalString(item, 'observedAt') && optionalString(item, 'url'));
    case 'SolutionCompare':
      return arrayOf(value, item => stringFields(item, ['id', 'title', 'summary', 'risk', 'scope'])
        && ['low', 'medium', 'high'].includes(item.risk as string) && stringArray(item.tradeoffs)
        && optionalBoolean(item, 'recommended') && optionalString(item, 'visualPreviewPath'));
    case 'VisualBeforeAfter':
      return value === null || (stringFields(value, [
        'beforeTitle', 'beforeTag', 'beforeTone', 'beforeCta', 'afterTitle', 'afterTag', 'afterTone', 'afterCta',
      ]) && arrayOf(value.beforeRows, stringArray) && arrayOf(value.afterRows, stringArray)
        && optionalString(value, 'beforeImageUrl') && optionalString(value, 'afterImageUrl')
        && (value.status === undefined || value.status === null || ['captured', 'partial', 'failed', 'unavailable', 'readonly'].includes(value.status as string))
        && optionalString(value, 'degradedReason') && optionalString(value, 'route')
        && optionalString(value, 'viewport')
        && (value.theme === undefined || value.theme === null || value.theme === 'light' || value.theme === 'dark')
        && optionalString(value, 'fixtureLabel')
        && optionalString(value, 'beforeRevision') && optionalString(value, 'afterRevision')
        && optionalString(value, 'beforeCapturedAt') && optionalString(value, 'afterCapturedAt')
        && optionalString(value, 'reproduceHint'));
    case 'DiffPreview':
      return value === null || (stringFields(value, ['branch', 'stats', 'testReport'])
        && (value.number === undefined || value.number === null || (typeof value.number === 'number' && Number.isFinite(value.number)))
        && optionalString(value, 'url')
        && (value.testStatus === undefined || value.testStatus === null || ['passed', 'failed', 'untested'].includes(value.testStatus as string))
        && arrayOf(value.lines, line => stringFields(line, ['t', 's']) && ['hunk', 'add', 'del', 'ctx'].includes(line.t as string)));
    case 'Checklist':
      return arrayOf(value, item => stringFields(item, ['id', 'text', 'owner']) && typeof item.done === 'boolean');
    case 'DataTable':
      return value === null || (isRecord(value) && !Object.hasOwn(value, '$bind') && stringArray(value.headers)
        && arrayOf(value.rows, row => isRecord(row) && !Object.hasOwn(row, '$bind')
          && stringArray(row.cells) && optionalBoolean(row, 'hl')));
    case 'HypothesisTree':
      return arrayOf(value, item => stringFields(item, ['id', 'status', 'title', 'note'])
        && ['supported', 'testing', 'refuted'].includes(item.status as string));
    case 'MemoryList':
      return arrayOf(value, item => stringFields(item, ['verdict', 'text'])
        && ['improved', 'neutral', 'regressed', 'inconclusive'].includes(item.verdict as string)
        && optionalString(item, 'id', false) && optionalString(item, 'createdAt'));
    default:
      return true;
  }
}

/** Validates the closed catalog, graph, and action allowlist without executing anything. */
export function validateA2UISurface(spec: unknown): A2UIValidationResult {
  const errors: string[] = [];
  const fail = (message: string) => {
    if (errors.length < 32) errors.push(message);
  };

  if (!isRecord(spec)) {
    return { ok: false, errors: ['Surface JSON must be an object'], error: 'Surface JSON must be an object' };
  }
  if (spec.version !== A2UI_VERSION) fail(`Unsupported surface version: ${String(spec.version)}`);
  if (spec.catalogId !== undefined && spec.catalogId !== A2UI_CATALOG_ID) {
    fail(`Unsupported catalog: ${String(spec.catalogId)}`);
  }
  if (!isNonEmptyString(spec.rootId)) fail('rootId must be a non-empty string');
  if (!Array.isArray(spec.components)) {
    fail('components must be an array');
    return { ok: false, errors, error: errors.join('; ') };
  }
  if (spec.components.length > MAX_COMPONENTS) {
    fail(`Surface has ${spec.components.length} components; the limit is ${MAX_COMPONENTS}`);
    return { ok: false, errors, error: errors.join('; ') };
  }

  // Reject prototype-polluting keys and dangerous pointer segments anywhere in the document.
  const stack: Array<{ value: unknown; depth: number }> = [{ value: spec, depth: 0 }];
  while (stack.length) {
    const current = stack.pop()!;
    if (current.depth > MAX_NESTED_OBJECT_DEPTH) {
      fail(`Surface JSON nesting exceeds ${MAX_NESTED_OBJECT_DEPTH} levels`);
      continue;
    }
    if (Array.isArray(current.value)) {
      for (const item of current.value) stack.push({ value: item, depth: current.depth + 1 });
      continue;
    }
    if (typeof current.value === 'number' && !Number.isFinite(current.value)) fail('Expected a finite number');
    if (!isRecord(current.value)) continue;
    for (const [key, value] of Object.entries(current.value)) {
      if (FORBIDDEN_KEYS.has(key)) fail(`Forbidden object key: ${key}`);
      if (key === '$bind' && (!isSafeJsonPointer(value) || Object.keys(current.value).length !== 1)) {
        fail(`Unsafe or invalid JSON pointer binding: ${String(value)}`);
      }
      stack.push({ value, depth: current.depth + 1 });
    }
  }

  const ids = new Set<string>();
  const byId = new Map<string, Record<string, unknown>>();
  const childrenById = new Map<string, string[]>();

  for (let index = 0; index < spec.components.length; index++) {
    const component: unknown = spec.components[index];
    if (!isRecord(component)) {
      fail(`components[${index}] must be an object`);
      continue;
    }
    if (!isNonEmptyString(component.id)) {
      fail(`components[${index}] is missing a non-empty id`);
      continue;
    }
    if (ids.has(component.id)) fail(`Duplicate component id: ${component.id}`);
    ids.add(component.id);
    byId.set(component.id, component);

    if (!isNonEmptyString(component.type) || !COMPONENT_TYPES.has(component.type)) {
      fail(`Component "${component.id}" uses a disallowed type: ${String(component.type)}`);
    }

    if (component.children !== undefined) {
      if (component.type !== 'Stack' && component.type !== 'Grid' && component.type !== 'Section') {
        fail(`Component "${component.id}" cannot have children`);
      }
      if (!Array.isArray(component.children)) {
        fail(`Component "${component.id}" children must be an array of component ids`);
      } else {
        const children: string[] = [];
        const seenChildren = new Set<string>();
        for (const child of component.children) {
          if (typeof child !== 'string' || !child) {
            fail(`Component "${component.id}" has an invalid child id`);
            continue;
          }
          if (seenChildren.has(child)) fail(`Component "${component.id}" repeats child "${child}"`);
          seenChildren.add(child);
          children.push(child);
        }
        childrenById.set(component.id, children);
      }
    }

    if (briefingTypes.some(type => type === component.type)) {
      if (!validBriefing(component, binding)) fail(`Component "${component.id}" has invalid ${component.type} fields`);
      continue;
    }
    if (!validTreeComponent(component)) fail(`Component "${component.id}" requires a read-only tree binding`);
    const richField = component.type === 'VisualBeforeAfter' ? 'data'
      : component.type === 'DiffPreview' ? 'pr'
        : component.type === 'DataTable' ? 'table'
          : ['EvidenceList', 'SolutionCompare', 'Checklist', 'HypothesisTree', 'MemoryList'].includes(String(component.type)) ? 'items' : null;
    const props = component.props;
    if (props !== undefined && (!isRecord(props) || Object.hasOwn(props, '$bind'))) {
      fail(`Component "${component.id}" has invalid props`);
    }
    if (component.type === 'MetricCard' && !binding(component.value) && !(isRecord(props) && binding(props.value))) {
      fail(`MetricCard "${component.id}" requires a value binding`);
    }
    const title = component.title ?? (isRecord(props) ? props.title : undefined);
    if ((component.type === 'StatusBanner' || component.type === 'Callout') && !text(title) && !binding(title)) {
      fail(`${component.type} "${component.id}" requires a title`);
    }
    for (const fields of [component, props]) {
      if (!isRecord(fields)) continue;
      for (const [key, value] of Object.entries(fields)) {
        if (['id', 'type', 'props', 'children'].includes(key)) {
          if (fields === props) fail(`Component "${component.id}" cannot place ${key} in props`);
          continue;
        }
        if (key === 'child' && ['Section', 'Grid', 'Stack'].includes(String(component.type))) {
          fail(`Component "${component.id}" requires children as an array of ids`);
        }
        if (key === 'actions' || value === undefined || binding(value)) continue;
        const shapes = literalFields[String(component.type)];
        const valid = key === richField ? validRichLiteral(String(component.type), value)
          : shapes && Object.hasOwn(shapes, key) ? shapes[key](value)
            : value === null || typeof value !== 'object';
        if (!valid) fail(`Component "${component.id}" has invalid ${key} literal`);
      }
      const actions = fields.actions;
      if (actions === undefined) continue;
      if (component.type !== 'ActionBar') fail(`Only ActionBar can have actions`);
      if (!Array.isArray(actions)) {
        fail(`ActionBar "${component.id}" actions must be an array`);
        continue;
      }
      for (const [actionIndex, action] of actions.entries()) {
        if (!isRecord(action)) {
          fail(`ActionBar "${component.id}" actions[${actionIndex}] must be an object`);
          continue;
        }
        const actionId = action.actionId;
        if (action.style !== undefined && !['primary', 'positive', 'secondary'].includes(action.style as string)) {
          fail(`ActionBar "${component.id}" has an invalid action style`);
        }
        if (action.label !== undefined && !text(action.label) && !binding(action.label)) fail('Invalid action label');
        if (action.payload !== undefined && !isRecord(action.payload)) fail('Invalid action payload');
        if (typeof actionId !== 'string' || !ACTION_IDS.has(actionId)) {
          fail(`ActionBar "${component.id}" has disallowed actionId: ${String(actionId)}`);
        }
      }
    }
  }

  if (isNonEmptyString(spec.rootId) && !ids.has(spec.rootId)) {
    fail(`rootId "${spec.rootId}" is not present in components`);
  }

  for (const [parent, children] of childrenById) {
    for (const child of children) {
      if (!ids.has(child)) fail(`Component "${parent}" references missing child "${child}"`);
    }
  }

  // Detect cycles across the whole graph, including unreachable components.
  const visiting = new Set<string>();
  const visited = new Set<string>();
  const visitCycle = (id: string, path: string[]): void => {
    if (visited.has(id)) return;
    if (visiting.has(id)) {
      fail(`Cyclic component graph detected: ${[...path, id].join(' -> ')}`);
      return;
    }
    visiting.add(id);
    for (const child of childrenById.get(id) ?? []) {
      if (ids.has(child)) visitCycle(child, [...path, id]);
    }
    visiting.delete(id);
    visited.add(id);
  };
  for (const id of ids) visitCycle(id, []);

  // Depth is measured from the rendered root. Memoize shared children so a DAG with many
  // converging paths costs O(nodes + edges), not one recursive walk per possible path.
  if (isNonEmptyString(spec.rootId) && ids.has(spec.rootId)) {
    const depthMemo = new Map<string, number>();
    const expandedMemo = new Map<string, number>();
    const depthVisiting = new Set<string>();
    const depthWalk = (id: string): number => {
      const cached = depthMemo.get(id);
      if (cached !== undefined) return cached;
      if (depthVisiting.has(id)) return 0; // The cyclic graph was already rejected above.
      depthVisiting.add(id);
      let deepestChild = 0;
      let expanded = 1;
      for (const child of childrenById.get(id) ?? []) {
        if (!ids.has(child)) continue;
        deepestChild = Math.max(deepestChild, depthWalk(child));
        expanded = Math.min(MAX_EXPANDED_NODES + 1, expanded + (expandedMemo.get(child) ?? 0));
      }
      depthVisiting.delete(id);
      const depth = 1 + deepestChild;
      depthMemo.set(id, depth);
      expandedMemo.set(id, expanded);
      return depth;
    };
    if (depthWalk(spec.rootId) > MAX_DEPTH) {
      fail(`Component tree exceeds maximum depth of ${MAX_DEPTH}`);
    }
    if ((expandedMemo.get(spec.rootId) ?? 0) > MAX_EXPANDED_NODES) {
      fail(`Rendered component graph exceeds ${MAX_EXPANDED_NODES} expanded nodes`);
    }
  }

  if (errors.length) {
    return { ok: false, errors, error: errors.join('; ') };
  }
  return { ok: true, errors: [] };
}

export function assertValidA2UISurface(spec: unknown): asserts spec is A2UISurfaceSpec {
  const result = validateA2UISurface(spec);
  if (!result.ok) throw new Error(result.error);
}

const FORBIDDEN_POINTER_SEGMENTS = new Set(['__proto__', 'constructor', 'prototype']);

function decodePointerSegment(segment: string): string | null {
  // RFC 6901 permits only ~0 and ~1 escapes; an unfinished or unknown escape is invalid.
  if (/~(?:[^01]|$)/.test(segment)) return null;
  return segment.replace(/~1/g, '/').replace(/~0/g, '~');
}

/** Returns decoded RFC6901 segments, or null for malformed/polluting pointers. */
export function safeJsonPointerSegments(pointer: unknown): string[] | null {
  if (pointer === '') return [];
  if (typeof pointer !== 'string' || !pointer.startsWith('/')) return null;
  const rawSegments = pointer.slice(1).split('/');
  const segments: string[] = [];
  for (const rawSegment of rawSegments) {
    const segment = decodePointerSegment(rawSegment);
    if (segment === null) return null;
    if (FORBIDDEN_POINTER_SEGMENTS.has(segment)) return null;
    segments.push(segment);
  }
  return segments;
}

export function isSafeJsonPointer(pointer: unknown): pointer is string {
  return safeJsonPointerSegments(pointer) !== null;
}

/** Own-property-only JSON Pointer lookup. Invalid/polluting pointers resolve to undefined. */
export function resolveJsonPointer(data: unknown, pointer: string): unknown {
  const segments = safeJsonPointerSegments(pointer);
  if (!segments) return undefined;
  let current: unknown = data;
  for (const segment of segments) {
    if (current === null || current === undefined) return undefined;
    if (typeof current !== 'object') return undefined;
    if (Array.isArray(current)) {
      if (!/^(?:0|[1-9]\d*)$/.test(segment)) return undefined;
      const index = Number(segment);
      if (!Number.isSafeInteger(index) || index >= current.length || !Object.hasOwn(current, index)) return undefined;
      current = current[index];
      continue;
    }
    if (!Object.hasOwn(current, segment)) return undefined;
    current = (current as Record<string, unknown>)[segment];
  }
  return current;
}

/** A2UI binding resolution is deliberately one level: `{ $bind }` replaces the whole value. */
export function resolveBinding(value: unknown, data: unknown): unknown {
  if (isRecord(value) && Object.hasOwn(value, '$bind')) {
    return Object.keys(value).length === 1 && isSafeJsonPointer(value.$bind)
      ? resolveJsonPointer(data, value.$bind)
      : undefined;
  }
  return value;
}

const bind = (pointer: string) => ({ $bind: pointer });

function component(id: string, type: A2UIComponentType, fields: Record<string, unknown> = {}): A2UIComponent {
  return { id, type, ...fields };
}

function action(label: string, actionId: AllowedSurfaceActionId, style: A2UIAction['style'] = 'secondary'): A2UIAction {
  return { label, actionId, style };
}

function nativeChecks(data: GoalSurfaceDataModel): A2UIComponent[] {
  const checks: A2UIComponent[] = [];
  if (data.acceptanceTree) checks.push(component('acceptance', 'AcceptanceTreeCard', { tree: bind('/acceptanceTree') }));
  if (data.mountedVerifyTree) checks.push(component('verify', 'VerifyTreeExplorer', { mounted: bind('/mountedVerifyTree') }));
  if (data.deliveryChecks && (!data.mountedVerifyTree || data.executionTasks || data.verifySummary?.guards.length)) {
    checks.push(component('delivery', 'DeliveryChecks', { checks: bind('/deliveryChecks') }));
  }
  return checks;
}

// Called only on a validated generated graph. A detached widget cannot make a check visible.
export function includeBriefingChecks(surface: A2UISurfaceSpec, data: GoalSurfaceDataModel): A2UISurfaceSpec {
  const nodes = new Map(surface.components.map(node => [node.id, node]));
  const reachable = new Set([surface.rootId]);
  const types = new Set<A2UIComponentType>();
  for (const id of reachable) {
    const node = nodes.get(id)!;
    types.add(node.type);
    for (const child of node.children ?? []) reachable.add(child);
  }
  if (!briefingTypes.some(type => types.has(type))) return surface;
  const missing = nativeChecks(data).filter(node => !types.has(node.type));
  if (!missing.length) return surface;

  const unique = (id: string) => {
    while (nodes.has(id)) id += '-';
    return id;
  };
  const checks = missing.map(node => ({ ...node, id: unique(node.id) }));
  const root = component(unique('briefing'), 'Stack', { children: [surface.rootId, ...checks.map(node => node.id)] });
  return { ...surface, rootId: root.id, components: [root, ...surface.components, ...checks] };
}

/**
 * Deterministic, zero-LLM surface synthesis. Runs on page open and after stage transitions;
 * all volatile values stay in the DataModel so a cached surface can bind fresh state.
 */
export function synthesizeGoalSurface(
  goalId: string,
  stage: GoalSurfaceStage,
  dataModel: GoalSurfaceDataModel,
): A2UISurfaceSpec {
  const nodes: A2UIComponent[] = [];
  const rootChildren: string[] = [];
  const add = (node: A2UIComponent): string => {
    nodes.push(node);
    return node.id;
  };
  const root = (children: string[]) => {
    nodes.unshift(component('root', 'Stack', { children }));
    return {
      version: A2UI_VERSION,
      catalogId: A2UI_CATALOG_ID,
      surfaceId: `goal-${goalId}-${stage}`,
      rootId: 'root',
      components: nodes,
    } satisfies A2UISurfaceSpec;
  };

  const freshness = dataModel.metric?.freshness ?? 'unavailable';
  const highEvidence = dataModel.evidence?.some(item => item.severity === 'high') ?? false;
  const hasAfter = typeof dataModel.metric.after === 'number' && Number.isFinite(dataModel.metric.after);
  const watch = dataModel.metric.watch;
  const cycleId = dataModel.loop?.cycleId;
  const watchFreshness = watch?.freshness ?? 'unavailable';
  const ownsAfter = hasAfter && watch !== undefined && !!cycleId
    && watch.cycleId === cycleId
    && typeof watch.afterValue === 'number' && Number.isFinite(watch.afterValue)
    && watch.afterValue === dataModel.metric.after;
  const showAfter = ownsAfter && (watchFreshness === 'fresh' || watchFreshness === 'stale');
  // The owner qualifies reflection, matching memory, and verdict. This sink only checks lineage.
  const watchVerdict = ownsAfter && watchFreshness === 'fresh'
    && typeof watch?.beforeValue === 'number' && Number.isFinite(watch.beforeValue)
    ? watch?.verdict : undefined;
  const bannerTone = stage === 'watch'
    ? watchVerdict === 'improved' ? 'success' : watchVerdict === 'regressed' ? 'danger' : 'neutral'
    : freshness === 'unavailable' ? 'warning'
      : stage === 'decide' ? 'warning'
        : stage === 'review' ? 'info'
          : highEvidence ? 'danger' : 'info';
  const bannerTitle = stage === 'explore'
    ? 'Grounded observations and open hypotheses'
    : stage === 'decide'
      ? 'Choose the direction; a human starts the sandbox build'
      : stage === 'review'
        ? 'Review the sandbox evidence and pull request'
        : !hasAfter
          ? 'Watch outcome has not been measured'
          : !ownsAfter
            ? 'Watch measurement is not attributed to the current cycle'
            : watchFreshness !== 'fresh'
              ? 'Watch outcome is not verified by fresh telemetry'
              : watchVerdict === 'improved'
                ? 'Watching a measured improvement'
                : watchVerdict === 'regressed'
                  ? 'Measured regression needs attention'
                  : watchVerdict === 'neutral'
                    ? 'Watching measured outcomes'
                    : 'Watch outcome remains unverified';

  add(component('banner', 'StatusBanner', {
    tone: bannerTone,
    title: bannerTitle,
    subtitle: bind(dataModel.latestProgress ? '/latestProgress' : '/goal/sinceDelta'),
  }));
  rootChildren.push('banner');

  for (const check of nativeChecks(dataModel)) rootChildren.push(add(check));

  const metricValuePointer = stage === 'watch' && showAfter ? '/metric/after' : '/metric/current';
  const metricDeltaPointer = stage === 'watch' && showAfter ? '/metric/afterDelta' : '/metric/delta';
  const metricIds: string[] = [];
  add(component('m1', 'MetricCard', {
    label: bind('/metric/label'),
    value: bind(metricValuePointer),
    unit: bind('/metric/unit'),
    target: bind('/metric/target'),
    delta: bind(metricDeltaPointer),
    note: bind('/metric/reason'),
    freshness: bind(stage === 'watch' && showAfter ? '/metric/watch/freshness' : '/metric/freshness'),
    sparkline: bind(stage === 'watch' && showAfter ? '/metric/watchHistory' : '/metric/history'),
  }));
  metricIds.push('m1');
  if (dataModel.secondaryMetric) {
    add(component('m2', 'MetricCard', {
      label: bind('/secondaryMetric/label'),
      value: bind('/secondaryMetric/current'),
      unit: bind('/secondaryMetric/unit'),
      target: bind('/secondaryMetric/target'),
      delta: bind('/secondaryMetric/delta'),
      note: bind('/secondaryMetric/reason'),
      freshness: bind('/secondaryMetric/freshness'),
      sparkline: bind('/secondaryMetric/history'),
    }));
    metricIds.push('m2');
  }
  add(component('kpis', 'Grid', { columns: metricIds.length > 1 ? 2 : 1, children: metricIds }));

  if (stage === 'explore') {
    rootChildren.push('kpis');
    add(component('trend', 'TrendChart', {
      title: 'Metric history',
      points: bind('/metric/history'),
      target: bind('/metric/target'),
      unit: bind('/metric/unit'),
      direction: bind('/metric/direction'),
    }));
    rootChildren.push('trend');
    add(component('ev', 'EvidenceList', { title: 'Evidence', items: bind('/evidence') }));
    rootChildren.push('ev');
    add(component('hyp', 'HypothesisTree', { title: 'Hypotheses', items: bind('/hypotheses') }));
    add(component('hypSec', 'Section', { title: 'Hypothesis tree', open: false, children: ['hyp'] }));
    rootChildren.push('hypSec');
    add(component('act', 'ActionBar', {
      hint: freshness === 'unavailable' ? 'Telemetry is unavailable; retry the probe before deciding.' : 'Evidence is grounded and ready for review.',
      actions: [
        action('Run probe', 'run_probe'),
        action('Continue to options', 'advance_stage', 'primary'),
      ],
    }));
    rootChildren.push('act');
    return root(rootChildren);
  }

  if (stage === 'decide') {
    add(component('sols', 'SolutionCompare', {
      title: 'Solution options',
      items: bind('/solutions'),
      selectedId: bind('/selectedSolutionId'),
    }));
    rootChildren.push('sols');
    if (dataModel.visual) {
      add(component('vis', 'VisualBeforeAfter', { title: 'Before / after preview', data: bind('/visual') }));
      rootChildren.push('vis');
    }
    if (dataModel.table) {
      add(component('tbl', 'DataTable', { title: 'Comparison data', table: bind('/table') }));
      rootChildren.push('tbl');
    }
    add(component('ev', 'EvidenceList', { title: 'Grounded evidence', items: bind('/evidence') }));
    add(component('evSec', 'Section', { title: 'Evidence details', open: false, children: ['ev'] }));
    rootChildren.push('evSec');
    add(component('mem', 'MemoryList', { title: 'Prior lessons', items: bind('/memory') }));
    add(component('memSec', 'Section', { title: 'RewardMemory', open: false, children: ['mem'] }));
    rootChildren.push('memSec');
    add(component('act', 'ActionBar', {
      hint: 'Select an option, then start an isolated sandbox build. Human review and merge remain required.',
      actions: [
        action('Dismiss cycle', 'dismiss_cycle'),
        action('Build selected solution', 'start_build', 'primary'),
      ],
    }));
    rootChildren.push('act');
    return root(rootChildren);
  }

  if (stage === 'review') {
    rootChildren.push('kpis');
    if (dataModel.visual) {
      add(component('vis', 'VisualBeforeAfter', { title: 'Visual verification', data: bind('/visual') }));
      rootChildren.push('vis');
    }
    add(component('diff', 'DiffPreview', { pr: bind('/pr') }));
    rootChildren.push('diff');
    add(component('chk', 'Checklist', { title: 'Human merge gate', items: bind('/checklist') }));
    rootChildren.push('chk');
    if (dataModel.table) {
      add(component('tbl', 'DataTable', { title: 'Verification data', table: bind('/table') }));
      rootChildren.push('tbl');
    }
    add(component('act', 'ActionBar', {
      hint: 'A human must review and merge the pull request. Reflection only measures outcomes.',
      actions: [
        action('Refresh reflection', 'refresh_reflect'),
        action('Continue to watch', 'advance_stage', 'positive'),
      ],
    }));
    rootChildren.push('act');
    return root(rootChildren);
  }

  // watch
  rootChildren.push('kpis');
  const degradedFollowUp = !watchVerdict && dataModel.loop?.state === 'degraded';
  if (degradedFollowUp || watchVerdict === 'regressed' || watchVerdict === 'neutral' || watchVerdict === 'inconclusive') {
    const replanTitle = degradedFollowUp
      ? 'Replanning required: loop is degraded after prior regression'
      : watchVerdict === 'regressed'
        ? 'Replanning required: measured regression'
        : watchVerdict === 'neutral'
          ? 'Replanning cue: target metric did not move'
          : 'Replanning cue: outcome remains inconclusive';
    const replanDetail = degradedFollowUp
      ? 'A prior regression opened a fresh observation cycle. Review RewardMemory lessons and run a fresh probe before starting another build.'
      : watchVerdict === 'regressed'
        ? 'The post-merge reading regressed against baseline. Inspect RewardMemory lessons and run a fresh probe before starting another build.'
        : watchVerdict === 'neutral'
          ? 'The post-merge reading stayed flat against baseline. Re-check the hypothesis and evidence before spending another cycle.'
          : 'Telemetry is incomplete or missing a valid baseline. Refresh reflection or run a fresh probe before deciding.';
    add(component('replan', 'Callout', {
      tone: degradedFollowUp || watchVerdict === 'regressed' ? 'danger' : 'warning',
      title: replanTitle,
      subtitle: replanDetail,
    }));
    rootChildren.push('replan');
  }
  add(component('trend', 'TrendChart', {
    title: showAfter ? 'Watch window' : 'Current metric history',
    points: bind(showAfter ? '/metric/watchHistory' : '/metric/history'),
    target: bind('/metric/target'),
    unit: bind('/metric/unit'),
    direction: bind('/metric/direction'),
  }));
  rootChildren.push('trend');
  add(component('mem', 'MemoryList', { title: 'RewardMemory', items: bind('/memory') }));
  rootChildren.push('mem');
  if (dataModel.table) {
    add(component('tbl', 'DataTable', { title: 'Archived comparison', table: bind('/table') }));
    add(component('tblSec', 'Section', { title: 'Archived data', open: false, children: ['tbl'] }));
    rootChildren.push('tblSec');
  }
  const needsReplan = degradedFollowUp || watchVerdict === 'regressed' || watchVerdict === 'neutral' || watchVerdict === 'inconclusive';
  const watchActions: A2UIAction[] = [
    action('Refresh reflection', 'refresh_reflect', !degradedFollowUp && (!showAfter || watchFreshness !== 'fresh') ? 'primary' : 'secondary'),
  ];
  if (needsReplan || !showAfter) {
    watchActions.push(action('Run probe', 'run_probe', degradedFollowUp || watchVerdict === 'regressed' ? 'primary' : 'secondary'));
  }
  if (dataModel.loop) {
    watchActions.push(
      dataModel.loop.state === 'paused'
        ? action('Resume loop', 'resume_loop')
        : action('Pause loop', 'pause_loop'),
    );
  }
  add(component('act', 'ActionBar', {
    hint: degradedFollowUp || watchVerdict === 'regressed'
      ? 'Regression detected; run a fresh probe to open a new observation cycle before building.'
      : watchVerdict === 'improved'
        ? 'Verified improvement is being watched; refresh reflection or pause the loop anytime.'
        : 'Refresh reflection to check post-change telemetry, or run a fresh probe to inspect new signals.',
    actions: watchActions,
  }));
  rootChildren.push('act');
  return root(rootChildren);
}

interface OverrideMetadata {
  stateHash?: string;
  generatorAgent?: string;
  generatorModel?: string | null;
  trigger?: 'user_generate' | 'reactive' | 'mcp' | 'inspector';
}

export interface OverrideRecord extends OverrideMetadata {
  revision?: number;
  goalId: string;
  stage: GoalSurfaceStage | null;
  authoredBy: string;
  surface: A2UISurfaceSpec;
  updatedAt: string;
}

export interface GoalSurfaceOverrideRead extends OverrideMetadata {
  revision?: number;
  surface: A2UISurfaceSpec | null;
  source: 'agent_override' | 'synthesized';
  validationError?: string;
  authoredBy?: string;
  updatedAt?: string;
}

export type SurfaceChange = {
  goalId: string;
  stage: GoalSurfaceStage | null;
  source: GoalSurfaceOverrideRead['source'];
  revision: number;
  status: 'generating' | 'ready' | 'failed' | 'reset';
  authoredBy?: string;
  stateHash?: string;
  error?: string;
  detail?: string;
};
export type SurfaceListener = (change: SurfaceChange) => void;

function goalDirectory(dataDir: string, goalId: string): string {
  const safe = goalId.replace(/[^a-zA-Z0-9._-]/g, '_').slice(0, 72) || 'goal';
  const digest = createHash('sha256').update(goalId).digest('hex').slice(0, 16);
  return join(dataDir, 'goal-surfaces', `${safe}-${digest}`);
}

const MAX_GOAL_STATE_DIRS = 256;
const MAX_CHECKLIST_ITEMS = 200;
export const MAX_SURFACE_JSON_BYTES = 128 * 1024;

function surfaceJsonBytes(surface: unknown): number | null {
  try {
    const json = JSON.stringify(surface);
    return json === undefined ? null : Buffer.byteLength(json, 'utf8');
  } catch {
    return null;
  }
}

function atomicWriteJson(path: string, value: unknown): void {
  mkdirSync(join(path, '..'), { recursive: true });
  const temp = `${path}.${process.pid}.${randomUUID()}.tmp`;
  writeFileSync(temp, `${JSON.stringify(value, null, 2)}\n`, { encoding: 'utf8', mode: 0o600 });
  renameSync(temp, path);
}

function readJson(path: string): unknown {
  return JSON.parse(readFileSync(path, 'utf8'));
}

/** File-backed agent overrides and checklist state; all reads fail closed to synthesized UI. */
export class GoalSurfaceStore {
  private readonly listeners = new Set<SurfaceListener>();

  constructor(private readonly dataDir: string) {}

  subscribe(listener: SurfaceListener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private notify(goalId: string, stage: GoalSurfaceStage | null, status: 'ready' | 'reset', saved?: OverrideRecord): void {
    if (!this.listeners.size) return;
    const record = saved ?? this.readOverride(goalId, stage ?? this.getStoredStage(goalId) ?? 'explore');
    const change: SurfaceChange = {
      goalId, stage, status, source: record.surface ? 'agent_override' : 'synthesized',
      revision: record.revision ?? 0, authoredBy: record.authoredBy, stateHash: record.stateHash,
    };
    for (const listener of this.listeners) {
      try { listener(change); } catch { /* A disconnected reader cannot undo a committed write. */ }
    }
  }

  private settings(goalId: string): { revision: number; reactive: boolean } {
    const path = join(this.dir(goalId), 'settings.json');
    if (existsSync(path)) {
      const value = readJson(path);
      if (isRecord(value) && Number.isSafeInteger(value.revision)) {
        return { revision: value.revision as number, reactive: value.reactive === true };
      }
    }
    return { revision: 0, reactive: false };
  }

  getReactiveEnabled(goalId: string): boolean {
    try { return this.settings(goalId).reactive; } catch { return false; }
  }

  setReactiveEnabled(goalId: string, reactive: boolean): void {
    this.prepareGoalWrite(goalId);
    atomicWriteJson(join(this.dir(goalId), 'settings.json'), { ...this.settings(goalId), reactive });
  }

  private dir(goalId: string): string {
    if (!isNonEmptyString(goalId) || goalId.length > 200) {
      throw new GoalSurfaceValidationError('goalId must be a non-empty string of at most 200 characters');
    }
    return goalDirectory(this.dataDir, goalId);
  }

  /** Bound agent-created Goal state; retain the most recently written Goal directories. */
  private prepareGoalWrite(goalId: string): void {
    const dir = this.dir(goalId);
    const root = join(this.dataDir, 'goal-surfaces');
    if (existsSync(dir) || !existsSync(root)) return;
    const entries = readdirSync(root, { withFileTypes: true })
      .filter(entry => entry.isDirectory())
      .map(entry => {
        const path = join(root, entry.name);
        try { return { path, mtimeMs: statSync(path).mtimeMs }; }
        catch { return null; }
      })
      .filter((entry): entry is { path: string; mtimeMs: number } => entry !== null)
      .sort((a, b) => a.mtimeMs - b.mtimeMs || a.path.localeCompare(b.path));
    let count = entries.length;
    for (const oldest of entries) {
      if (count < MAX_GOAL_STATE_DIRS) break;
      rmSync(oldest.path, { recursive: true, force: true });
      count -= 1;
    }
  }

  private surfacePath(goalId: string, stage: GoalSurfaceStage | null): string {
    if (stage !== null && !GOAL_SURFACE_STAGES.includes(stage)) {
      throw new GoalSurfaceValidationError(`Invalid stage: ${String(stage)}`);
    }
    return join(this.dir(goalId), stage ? `surface-${stage}.json` : 'surface-default.json');
  }

  putOverride(
    goalId: string,
    stage: GoalSurfaceStage | null,
    surface: A2UISurfaceSpec,
    authoredBy = 'agent',
    options: OverrideMetadata & { activate?: boolean; reactive?: boolean } = {},
  ): OverrideRecord {
    const validation = validateA2UISurface(surface);
    if (!validation.ok) {
      throw new GoalSurfaceValidationError(validation.error, validation.errors);
    }
    if (stage !== null && !GOAL_SURFACE_STAGES.includes(stage)) {
      throw new GoalSurfaceValidationError(`Invalid stage: ${String(stage)}`);
    }
    const bytes = surfaceJsonBytes(surface);
    if (bytes === null) throw new GoalSurfaceValidationError('Surface must be JSON-serializable');
    if (bytes > MAX_SURFACE_JSON_BYTES) {
      throw new GoalSurfaceValidationError(`Surface JSON exceeds the ${MAX_SURFACE_JSON_BYTES}-byte persistence limit`);
    }
    this.prepareGoalWrite(goalId);
    // Reserve the next revision before publishing. A reset must not reuse an earlier revision.
    const settings = this.settings(goalId);
    const revision = settings.revision + 1;
    const { activate, reactive = settings.reactive, ...metadata } = options;
    atomicWriteJson(join(this.dir(goalId), 'settings.json'), { reactive, revision });
    const record: OverrideRecord = {
      ...metadata,
      revision,
      goalId,
      stage,
      authoredBy: authoredBy.slice(0, 120) || 'agent',
      surface,
      updatedAt: new Date().toISOString(),
    };
    atomicWriteJson(this.surfacePath(goalId, stage), record);
    if (activate && stage) this.writeStage(goalId, stage);
    this.notify(goalId, stage, 'ready', record);
    return record;
  }

  readOverride(goalId: string, stage: GoalSurfaceStage): GoalSurfaceOverrideRead {
    const candidates: Array<{ path: string; stage: GoalSurfaceStage | null }> = [
      { path: this.surfacePath(goalId, stage), stage },
      { path: this.surfacePath(goalId, null), stage: null },
    ];
    for (const candidate of candidates) {
      if (!existsSync(candidate.path)) continue;
      let parsed: unknown;
      try {
        parsed = readJson(candidate.path);
      } catch (error) {
        return {
          surface: null,
          source: 'synthesized',
          validationError: `Stored surface override is unreadable: ${errorMessage(error)}`,
        };
      }
      const record = isRecord(parsed) ? parsed : null;
      const surface = record?.surface;
      const bytes = surfaceJsonBytes(surface);
      if (bytes === null || bytes > MAX_SURFACE_JSON_BYTES) {
        return {
          surface: null,
          source: 'synthesized',
          validationError: bytes === null
            ? 'Stored surface override is not JSON-serializable'
            : `Stored surface override exceeds the ${MAX_SURFACE_JSON_BYTES}-byte persistence limit`,
        };
      }
      const validation = validateA2UISurface(surface);
      if (!validation.ok || !isRecord(surface)) {
        return {
          surface: null,
          source: 'synthesized',
          validationError: `Stored surface override was rejected: ${validation.ok ? 'invalid record' : validation.error}`,
        };
      }
      return {
        surface: surface as unknown as A2UISurfaceSpec,
        source: 'agent_override',
        revision: Number.isSafeInteger(record?.revision) ? record?.revision as number : undefined,
        stateHash: typeof record?.stateHash === 'string' ? record.stateHash : undefined,
        generatorAgent: typeof record?.generatorAgent === 'string' ? record.generatorAgent : undefined,
        generatorModel: typeof record?.generatorModel === 'string' || record?.generatorModel === null ? record.generatorModel : undefined,
        trigger: record?.trigger === 'user_generate' || record?.trigger === 'reactive'
          || record?.trigger === 'mcp' || record?.trigger === 'inspector' ? record.trigger : undefined,
        authoredBy: typeof record?.authoredBy === 'string' ? record.authoredBy : undefined,
        updatedAt: typeof record?.updatedAt === 'string' ? record.updatedAt : undefined,
      };
    }
    return { surface: null, source: 'synthesized' };
  }

  deleteOverride(goalId: string, stage?: GoalSurfaceStage): void {
    if (stage) {
      rmSync(this.surfacePath(goalId, stage), { force: true });
    } else {
      const dir = this.dir(goalId);
      if (existsSync(dir)) {
        for (const name of readdirSync(dir)) {
          if (name.startsWith('surface-') && name.endsWith('.json')) rmSync(join(dir, name), { force: true });
        }
      }
    }
    this.notify(goalId, stage ?? null, 'reset');
  }

  private checklistPath(goalId: string): string {
    return join(this.dir(goalId), 'checklist.json');
  }

  getChecklistState(goalId: string): Record<string, boolean> {
    const path = this.checklistPath(goalId);
    if (!existsSync(path)) return {};
    try {
      const parsed = readJson(path);
      if (!isRecord(parsed) || !isRecord(parsed.items)) return {};
      const items: Record<string, boolean> = {};
      for (const [id, done] of Object.entries(parsed.items).slice(0, MAX_CHECKLIST_ITEMS)) {
        if (typeof done === 'boolean' && id.length <= 200 && !FORBIDDEN_POINTER_SEGMENTS.has(id)) items[id] = done;
      }
      return items;
    } catch {
      return {};
    }
  }

  setChecklistItem(goalId: string, itemId: string, done: boolean): Record<string, boolean> {
    if (!isNonEmptyString(itemId) || itemId.length > 200 || FORBIDDEN_POINTER_SEGMENTS.has(itemId)) {
      throw new GoalSurfaceValidationError('checklist item id must be a non-empty string');
    }
    const items = this.getChecklistState(goalId);
    if (!Object.hasOwn(items, itemId) && Object.keys(items).length >= MAX_CHECKLIST_ITEMS) {
      throw new GoalSurfaceValidationError(`A Goal may store at most ${MAX_CHECKLIST_ITEMS} checklist items`);
    }
    this.prepareGoalWrite(goalId);
    items[itemId] = Boolean(done);
    atomicWriteJson(this.checklistPath(goalId), { goalId, updatedAt: new Date().toISOString(), items });
    this.notify(goalId, this.getStoredStage(goalId), 'ready');
    return items;
  }

  private stagePath(goalId: string): string {
    return join(this.dir(goalId), 'stage.json');
  }

  getStoredStage(goalId: string): GoalSurfaceStage | null {
    const path = this.stagePath(goalId);
    if (!existsSync(path)) return null;
    try {
      const parsed = readJson(path);
      const stage = isRecord(parsed) ? parsed.stage : null;
      return GOAL_SURFACE_STAGES.includes(stage as GoalSurfaceStage) ? stage as GoalSurfaceStage : null;
    } catch {
      return null;
    }
  }

  setStoredStage(goalId: string, stage: GoalSurfaceStage): void {
    if (!GOAL_SURFACE_STAGES.includes(stage)) {
      throw new GoalSurfaceValidationError(`Invalid stage: ${String(stage)}`);
    }
    this.prepareGoalWrite(goalId);
    this.writeStage(goalId, stage);
    this.notify(goalId, stage, 'ready');
  }

  private writeStage(goalId: string, stage: GoalSurfaceStage): void {
    atomicWriteJson(this.stagePath(goalId), { goalId, stage, updatedAt: new Date().toISOString() });
  }
}

export class GoalSurfaceValidationError extends Error {
  constructor(message: string, readonly errors: string[] = [message]) {
    super(message);
    this.name = 'GoalSurfaceValidationError';
  }
}

export function nextGoalSurfaceStage(stage: GoalSurfaceStage): GoalSurfaceStage {
  const index = GOAL_SURFACE_STAGES.indexOf(stage);
  return GOAL_SURFACE_STAGES[(index + 1) % GOAL_SURFACE_STAGES.length];
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
