import type { IncomingMessage, ServerResponse } from 'node:http';
import {
  ALLOWED_SURFACE_ACTION_IDS,
  computeSurfaceStateHash,
  GOAL_SURFACE_STAGES,
  GoalSurfaceValidationError,
  nextGoalSurfaceStage,
  synthesizeGoalSurface,
  type A2UISurfaceSpec,
  type GoalSurfaceStage,
  type GoalSurfaceGovernance,
} from './a2ui-goal-surface.js';
import { HttpError } from './errors.js';
import type { GenerationStatus, GoalSurfaceGenerator } from './goal-surface-generator.js';
import {
  ProductLoopsService,
  type LoopCycle,
  type ProductLoopRecord,
} from './product-loops.js';
import { createStitchToolBridge } from './stitch-tool-bridge.js';
import {
  isValidSuggestionGoalId,
  MAX_EXTERNAL_BATCH_INPUT_ITEMS,
  normalizeExternalSuggestionBatch,
} from './suggestion-external-adapters.js';

export type GoalDetailLoader = (goalId: string, stage?: GoalSurfaceStage) => Promise<unknown> | unknown;

export interface StitchLoopRouterDeps {
  loops?: ProductLoopsService;
  generator?: GoalSurfaceGenerator;
  activeStreamClients?: (goalId: string) => number;
  surfaceEvents: (req: IncomingMessage, res: ServerResponse, goalId: string) => void;
  goalDetailLoader?: GoalDetailLoader;
  goalDetailTimeoutMs?: number;
  readJson: (req: IncomingMessage) => Promise<any>;
  sendJson: (res: ServerResponse, status: number, body: unknown) => void;
}

interface GoalSurfaceEnvelope {
  ok: true;
  goalId: string;
  stage: GoalSurfaceStage;
  source: 'agent_override' | 'synthesized';
  revision: number;
  authoredBy: string | null;
  stateHash: string;
  overrideStateHash: string | null;
  reactive: boolean;
  generation: GenerationStatus;
  governance?: GoalSurfaceGovernance;
  deduped?: boolean;
  surface: A2UISurfaceSpec;
  dataModel: ReturnType<ProductLoopsService['buildGoalSurfaceDataModel']>;
  loop: ProductLoopRecord | null;
  activeCycle: LoopCycle | null;
  validationError?: string;
  updatedAt: string;
  toast?: string;
}

const GOAL_PREFIX = '/api/loopx/goal-surfaces';
const LOOP_PREFIX = '/api/loopx/stitch-loops';
const MCP_PATH = '/api/loopx/stitch-mcp';
const GOAL_ACTIONS = new Set<string>(ALLOWED_SURFACE_ACTION_IDS);

const messageOf = (error: unknown) => error instanceof Error ? error.message : String(error);

function isObject(value: unknown): value is Record<string, any> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function validateSegment(value: string, label: string): string {
  if (!value || value.length > 200 || /[\u0000-\u001f\u007f]/.test(value)) {
    throw new HttpError(400, `Invalid ${label}`);
  }
  return value;
}

function decodeSegment(raw: string, label: string): string {
  let value: string;
  try {
    value = decodeURIComponent(raw);
  } catch {
    throw new HttpError(400, `Invalid ${label}`);
  }
  return validateSegment(value, label);
}

function parseStage(raw: unknown, required = false): GoalSurfaceStage | null {
  if (raw === undefined || raw === null || raw === '') {
    if (required) throw new HttpError(400, `stage must be one of: ${GOAL_SURFACE_STAGES.join(', ')}`);
    return null;
  }
  if (typeof raw !== 'string' || !GOAL_SURFACE_STAGES.includes(raw as GoalSurfaceStage)) {
    throw new HttpError(400, `stage must be one of: ${GOAL_SURFACE_STAGES.join(', ')}`);
  }
  return raw as GoalSurfaceStage;
}

function requireLoopService(loops: ProductLoopsService | undefined): ProductLoopsService {
  if (!loops) throw new HttpError(503, 'Loop service is unavailable on this daemon');
  return loops;
}

function requireGoalLoop(loops: ProductLoopsService, goalId: string, loopId?: unknown): ProductLoopRecord {
  if (loopId !== undefined && loopId !== null && loopId !== '') {
    if (typeof loopId !== 'string') throw new HttpError(400, 'loopId must be a string');
    const loop = loops.getLoop(loopId);
    if (loop.goalId !== goalId) throw new HttpError(404, 'Loop is not attached to this Goal');
    return loop;
  }
  const loop = loops.latestLoopForGoal(goalId);
  if (!loop) throw new HttpError(409, 'No loop is attached to this Goal');
  return loop;
}

interface GoalPath {
  goalId: string;
  action?: 'action' | 'generate';
}

function parseGoalPath(path: string): GoalPath | null {
  if (path === GOAL_PREFIX || path === `${GOAL_PREFIX}/`) throw new HttpError(404, 'goalId is required');
  if (!path.startsWith(`${GOAL_PREFIX}/`)) return null;
  const rest = path.slice(GOAL_PREFIX.length + 1);
  const parts = rest.split('/');
  if (parts.length === 1) return { goalId: decodeSegment(parts[0], 'goalId') };
  if (parts.length === 2 && (parts[1] === 'action' || parts[1] === 'generate')) {
    return { goalId: decodeSegment(parts[0], 'goalId'), action: parts[1] };
  }
  throw new HttpError(404, 'Unknown goal-surface route');
}

interface LoopPath {
  loopId: string;
  cycleId?: string;
  action?: 'probe' | 'ingest' | 'select' | 'dismiss' | 'build' | 'reflect' | 'pr';
}

function parseStitchLoopPath(path: string): LoopPath | null {
  if (path === LOOP_PREFIX || path === `${LOOP_PREFIX}/`) return { loopId: '' };
  if (!path.startsWith(`${LOOP_PREFIX}/`)) return null;
  const parts = path.slice(LOOP_PREFIX.length + 1).split('/');
  if (parts.length === 1) return { loopId: decodeSegment(parts[0], 'loopId') };
  if (parts.length === 2 && (parts[1] === 'probe' || parts[1] === 'ingest')) {
    return { loopId: decodeSegment(parts[0], 'loopId'), action: parts[1] };
  }
  if (parts.length === 4 && parts[1] === 'cycles' && ['select', 'dismiss', 'build', 'reflect', 'pr'].includes(parts[3])) {
    return {
      loopId: decodeSegment(parts[0], 'loopId'),
      cycleId: decodeSegment(parts[2], 'cycleId'),
      action: parts[3] as NonNullable<LoopPath['action']>,
    };
  }
  throw new HttpError(404, 'Unknown loop route');
}

export function createStitchLoopRouter(deps: StitchLoopRouterDeps) {
  const detailCache = new Map<string, { at: number; value: unknown }>();
  const { generator } = deps;
  if (generator) {
    deps.loops?.setReactiveHook(goalId => generator.maybeGenerateReactive(goalId, deps.activeStreamClients, loadGoalDetail));
  }

  async function loadGoalDetail(goalId: string, stage?: GoalSurfaceStage, cacheOnly = false): Promise<unknown> {
    if (!deps.goalDetailLoader) return undefined;
    // Review must see the latest tree revision and owner gate, including loss of Core access.
    const cached = stage === 'review' ? undefined : detailCache.get(goalId);
    if (cached && Date.now() - cached.at < 5_000) return cached.value;
    if (cacheOnly) return undefined;
    try {
      const timeout = deps.goalDetailTimeoutMs ?? 2_500;
      const detail = await Promise.race([
        Promise.resolve().then(() => deps.goalDetailLoader!(goalId)),
        new Promise<undefined>(resolve => setTimeout(() => resolve(undefined), timeout).unref?.()),
      ]);
      if (stage !== 'review' && detail !== undefined) {
        if (detailCache.size >= 200) detailCache.delete(detailCache.keys().next().value ?? '');
        detailCache.set(goalId, { at: Date.now(), value: detail });
      }
      return detail;
    } catch {
      // Core status is supplementary. Its failure must not erase local evidence or overrides.
      return cached?.value;
    }
  }

  async function envelope(
    loops: ProductLoopsService,
    goalId: string,
    requestedStage?: GoalSurfaceStage | null,
    toast?: string,
    cacheOnly = false,
  ): Promise<GoalSurfaceEnvelope> {
    const detail = await loadGoalDetail(goalId, requestedStage ?? loops.currentSurfaceStage(goalId), cacheOnly);
    const loop = loops.latestLoopForGoal(goalId);
    const stage = requestedStage ?? loops.currentSurfaceStage(goalId, loop);
    const dataModel = loops.buildGoalSurfaceDataModel(goalId, detail, stage);
    const override = loops.surfaceStore.readOverride(goalId, stage);
    const surface = override.surface ?? synthesizeGoalSurface(goalId, stage, dataModel);
    return {
      ok: true,
      goalId,
      stage,
      source: override.source,
      revision: override.revision ?? 0,
      authoredBy: override.authoredBy ?? null,
      stateHash: computeSurfaceStateHash(stage, dataModel),
      overrideStateHash: override.stateHash ?? null,
      reactive: loops.surfaceStore.getReactiveEnabled(goalId),
      generation: generator?.statusOf(goalId, stage, override.revision ?? 0) ?? { status: 'idle' },
      ...(generator ? { governance: generator.governanceOf(goalId) } : {}),
      surface,
      dataModel,
      loop,
      activeCycle: loop?.cycle ?? null,
      ...(override.validationError ? { validationError: override.validationError } : {}),
      updatedAt: override.updatedAt ?? loop?.updatedAt ?? new Date().toISOString(),
      ...(toast ? { toast } : {}),
    };
  }

  async function handleGoal(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    method: string,
    parsed: GoalPath,
  ): Promise<void> {
    const loops = requireLoopService(deps.loops);
    const { goalId } = parsed;

    if (!parsed.action) {
      if (method === 'GET') {
        const stage = parseStage(url.searchParams.get('stage'));
        if (stage && url.searchParams.get('generation') === '1') {
          const generation = generator?.statusOf(goalId, stage) ?? { status: 'idle' };
          deps.sendJson(res, 200, { goalId, stage, generation, ...(generator ? { governance: generator.governanceOf(goalId) } : {}) });
          return;
        }
        deps.sendJson(res, 200, await envelope(loops, goalId, stage));
        return;
      }
      if (method === 'PUT') {
        const body = await deps.readJson(req);
        if (!isObject(body)) throw new HttpError(400, 'request body must be an object');
        const stage = parseStage(body.stage) ?? loops.currentSurfaceStage(goalId);
        const authoredBy = typeof body.authoredBy === 'string' ? body.authoredBy.slice(0, 120) : 'agent';
        loops.surfaceStore.putOverride(goalId, stage, body.surface, authoredBy, { trigger: 'inspector', activate: true });
        deps.sendJson(res, 200, await envelope(loops, goalId, stage, 'Goal surface saved'));
        return;
      }
      if (method === 'DELETE') {
        const stage = parseStage(url.searchParams.get('stage'));
        loops.surfaceStore.deleteOverride(goalId, stage ?? undefined);
        deps.sendJson(res, 200, await envelope(loops, goalId, stage, 'Agent surface override cleared'));
        return;
      }
      throw new HttpError(405, 'method not allowed');
    }

    if (method !== 'POST') throw new HttpError(405, 'method not allowed');
    const body = await deps.readJson(req);
    if (!isObject(body)) throw new HttpError(400, 'request body must be an object');
    const actionId = parsed.action === 'generate' ? 'regenerate_surface' : body.actionId;
    if (typeof actionId !== 'string' || !GOAL_ACTIONS.has(actionId)) {
      throw new HttpError(400, `Unknown or disallowed actionId: ${String(actionId)}`);
    }
    const payload = parsed.action === 'generate' ? body : isObject(body.payload) ? body.payload : {};
    const queryStage = parseStage(url.searchParams.get('stage'));
    if (actionId === 'regenerate_surface') {
      const stage = parseStage(payload.stage) ?? queryStage ?? undefined;
      const { instruction, agent, model, reactive } = payload;
      if (instruction !== undefined && (typeof instruction !== 'string' || instruction.length > 500)) {
        throw new HttpError(400, 'instruction must be a string of at most 500 characters');
      }
      if (agent !== undefined && (typeof agent !== 'string' || !agent.trim() || agent.length > 120)) {
        throw new HttpError(400, 'Invalid agent');
      }
      if (model != null && (typeof model !== 'string' || !model.trim() || model.length > 200)) {
        throw new HttpError(400, 'Invalid model');
      }
      if (reactive !== undefined && typeof reactive !== 'boolean') throw new HttpError(400, 'Invalid reactive flag');
      if (payload.async !== undefined && typeof payload.async !== 'boolean') throw new HttpError(400, 'Invalid async flag');
      if (payload.wait !== undefined && typeof payload.wait !== 'boolean') throw new HttpError(400, 'Invalid wait flag');
      if (!generator) throw new HttpError(409, 'no_surface_agent', { code: 'no_surface_agent' });
      const wait = payload.wait ?? !payload.async;
      const result = await generator.generate(goalId, { stage, instruction, agent, model, reactive, wait }, loadGoalDetail);
      if (result.accepted) {
        const current = await envelope(loops, goalId, result.stage, undefined, true);
        deps.sendJson(res, 202, { ...current, accepted: true, deduped: result.deduped });
        return;
      }
      const document = await envelope(loops, goalId, result.stage, 'Goal surface generated');
      deps.sendJson(res, 200, { ...document, deduped: result.deduped });
      return;
    }
    const currentStage = queryStage ?? loops.currentSurfaceStage(goalId);
    let responseStage: GoalSurfaceStage | null = queryStage;
    let toast = 'Action completed';

    if (actionId === 'advance_stage') {
      responseStage = nextGoalSurfaceStage(currentStage);
      loops.surfaceStore.setStoredStage(goalId, responseStage);
      toast = `Switched to ${responseStage}`;
    } else if (actionId === 'reset_surface') {
      const stage = payload.stage === undefined ? undefined : parseStage(payload.stage, true)!;
      loops.surfaceStore.deleteOverride(goalId, stage);
      responseStage = stage ?? queryStage;
      toast = 'Synthesized surface restored';
    } else if (actionId === 'toggle_checklist') {
      const itemId = payload.itemId ?? payload.id;
      if (typeof itemId !== 'string') throw new HttpError(400, 'payload.itemId is required');
      const previous = loops.surfaceStore.getChecklistState(goalId)[itemId] ?? false;
      const done = typeof payload.done === 'boolean'
        ? payload.done
        : typeof payload.checked === 'boolean' ? payload.checked : !previous;
      loops.surfaceStore.setChecklistItem(goalId, itemId, done);
      toast = done ? 'Checklist item marked done' : 'Checklist item reopened';
    } else if (actionId === 'run_probe') {
      const loop = requireGoalLoop(loops, goalId, payload.loopId);
      const result = await loops.runProbe(loop.id, { skipExternalTools: payload.skipExternalTools === true });
      toast = result.snapshot.freshness === 'unavailable'
        ? 'Probe unavailable; no healthy value was substituted'
        : `Probe complete: ${result.snapshot.value ?? 'no value'} ${result.snapshot.unit}`;
    } else if (actionId === 'select_solution') {
      const loop = requireGoalLoop(loops, goalId, payload.loopId);
      const cycleId = typeof payload.cycleId === 'string' ? payload.cycleId : loop.cycle?.id;
      if (!cycleId) throw new HttpError(409, 'No active cycle');
      if (typeof payload.solutionId !== 'string') throw new HttpError(400, 'payload.solutionId is required');
      await loops.selectSolution(loop.id, cycleId, payload.solutionId, { build: false });
      responseStage = 'decide';
      toast = 'Solution direction recorded';
    } else if (actionId === 'dismiss_cycle') {
      const loop = requireGoalLoop(loops, goalId, payload.loopId);
      const cycleId = typeof payload.cycleId === 'string' ? payload.cycleId : loop.cycle?.id;
      if (!cycleId) throw new HttpError(409, 'No active cycle');
      await loops.dismissCycle(loop.id, cycleId, payload.reason ?? 'Dismissed from Goal surface');
      responseStage = 'watch';
      toast = 'Cycle dismissed and saved to RewardMemory';
    } else if (actionId === 'start_build') {
      const loop = requireGoalLoop(loops, goalId, payload.loopId);
      const cycleId = typeof payload.cycleId === 'string' ? payload.cycleId : loop.cycle?.id;
      if (!cycleId) throw new HttpError(409, 'No active cycle');
      const result = await loops.buildCycle(loop.id, cycleId);
      if (result.activeCycle?.stage === 'failed') toast = 'Build failed; no pull request was opened';
      else if (result.activeCycle?.build?.prUrl) toast = 'PR opened; human review and merge required';
      else toast = 'Verified local branch ready; PR creation unavailable';
      responseStage = 'review';
    } else if (actionId === 'refresh_reflect') {
      const loop = requireGoalLoop(loops, goalId, payload.loopId);
      const cycleId = typeof payload.cycleId === 'string' ? payload.cycleId : loop.cycle?.id;
      if (!cycleId) throw new HttpError(409, 'No active cycle');
      const result = await loops.reflectCycle(loop.id, cycleId, {
        ...(isObject(payload.reflection) ? payload.reflection : payload),
        skipProbe: payload.skipProbe === true,
      });
      toast = `Reflection: ${result.memory?.verdict ?? 'inconclusive'}`;
    } else if (actionId === 'pause_loop' || actionId === 'resume_loop') {
      const loop = requireGoalLoop(loops, goalId, payload.loopId);
      await loops.updateLoop(loop.id, { paused: actionId === 'pause_loop' });
      toast = actionId === 'pause_loop' ? 'Loop paused' : 'Loop resumed';
    }

    deps.sendJson(res, 200, await envelope(loops, goalId, responseStage, toast));
  }

  async function handleLoops(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    method: string,
    parsed: LoopPath,
  ): Promise<void> {
    const loops = requireLoopService(deps.loops);
    if (!parsed.loopId) {
      if (method === 'GET') {
        const rawGoalId = url.searchParams.get('goalId') ?? url.searchParams.get('goal_id');
        const goalId = rawGoalId === null ? undefined : validateSegment(rawGoalId, 'goalId');
        deps.sendJson(res, 200, { ok: true, loops: loops.listLoops(goalId ? { goalId } : {}) });
        return;
      }
      if (method === 'POST') {
        const body = await deps.readJson(req);
        if (!isObject(body)) throw new HttpError(400, 'request body must be an object');
        const loop = await loops.create(body as any);
        const fresh = loops.getLoop(loop.id);
        deps.sendJson(res, 200, { ok: true, loop: fresh, activeCycle: fresh.cycle });
        return;
      }
      throw new HttpError(405, 'method not allowed');
    }

    const loop = loops.getLoop(parsed.loopId);
    if (!parsed.action) {
      if (method === 'GET') {
        const history = loop.cycle ? [loop.cycle, ...loop.cycleHistory] : [...loop.cycleHistory];
        deps.sendJson(res, 200, { ok: true, loop, activeCycle: loop.cycle, history, memory: loop.memory });
        return;
      }
      if (method === 'PATCH') {
        const body = await deps.readJson(req);
        if (!isObject(body)) throw new HttpError(400, 'request body must be an object');
        const updated = await loops.updateLoop(loop.id, body as any);
        deps.sendJson(res, 200, { ok: true, loop: updated });
        return;
      }
      throw new HttpError(405, 'method not allowed');
    }

    if (method !== 'POST') throw new HttpError(405, 'method not allowed');
    const body = await deps.readJson(req);
    if (!isObject(body)) throw new HttpError(400, 'request body must be an object');

    if (parsed.action === 'probe') {
      const result = await loops.runProbe(loop.id, { skipExternalTools: body.skipExternalTools === true });
      deps.sendJson(res, 200, { ok: true, loop: result.loop, activeCycle: result.activeCycle, snapshot: result.snapshot });
      return;
    }
    if (parsed.action === 'ingest') {
      const result = await loops.ingestSignal(loop.id, body.payload ?? body.signal ?? body);
      deps.sendJson(res, 200, { ok: true, loop: result.loop, activeCycle: result.activeCycle, snapshot: result.snapshot });
      return;
    }
    if (!parsed.cycleId) throw new HttpError(400, 'cycleId is required');

    if (parsed.action === 'select') {
      if (typeof body.solutionId !== 'string') throw new HttpError(400, 'solutionId is required');
      const result = await loops.selectSolution(loop.id, parsed.cycleId, body.solutionId, { build: body.build === true });
      const fresh = result.loop ?? loops.getLoop(loop.id);
      deps.sendJson(res, 200, { ok: true, loop: fresh, activeCycle: fresh.cycle });
      return;
    }
    if (parsed.action === 'dismiss') {
      if (typeof body.reason !== 'string' || !body.reason.trim()) throw new HttpError(400, 'reason is required');
      const result = loops.dismissCycle(loop.id, parsed.cycleId, body.reason);
      deps.sendJson(res, 200, { ok: true, loop: result.loop, activeCycle: result.activeCycle, memory: result.memory });
      return;
    }
    if (parsed.action === 'build') {
      const result = await loops.buildCycle(loop.id, parsed.cycleId);
      deps.sendJson(res, 200, { ok: true, loop: result.loop, activeCycle: result.activeCycle });
      return;
    }
    if (parsed.action === 'reflect') {
      const result = await loops.reflectCycle(loop.id, parsed.cycleId, body as any);
      deps.sendJson(res, 200, { ok: true, loop: result.loop, activeCycle: result.activeCycle, memory: result.memory });
      return;
    }
    if (parsed.action === 'pr') {
      const updated = loops.linkPullRequest(loop.id, parsed.cycleId, body);
      deps.sendJson(res, 200, { ok: true, loop: updated, activeCycle: updated.cycle });
      return;
    }
    throw new HttpError(404, 'Unknown loop action');
  }

  async function handleMcp(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    method: string,
  ): Promise<void> {
    const loops = requireLoopService(deps.loops);
    if (method !== 'POST') throw new HttpError(405, 'MCP endpoint accepts POST JSON-RPC messages');
    const rawGoalId = url.searchParams.get('goalId') ?? url.searchParams.get('goal_id');
    // URLSearchParams has already percent-decoded the query string exactly once.
    const goalId = rawGoalId === null ? undefined : validateSegment(rawGoalId, 'goalId');
    const writeFlag = url.searchParams.get('write') ?? url.searchParams.get('allowWrites');
    const bridge = createStitchToolBridge({
      loops,
      ...(goalId ? { goalId } : {}),
      allowWrites: writeFlag === '1' || writeFlag === 'true',
      goalDetailLoader: deps.goalDetailLoader,
    });
    const body = await deps.readJson(req);
    if (Array.isArray(body)) {
      if (body.length === 0) {
        deps.sendJson(res, 200, { jsonrpc: '2.0', id: null, error: { code: -32600, message: 'Invalid Request' } });
        return;
      }
      const responses: Record<string, unknown>[] = [];
      for (const message of body) {
        const response = await bridge.handleRpc(message);
        if (response) responses.push(response);
      }
      if (!responses.length) {
        res.writeHead(202);
        res.end();
      } else {
        deps.sendJson(res, 200, responses);
      }
      return;
    }
    const response = await bridge.handleRpc(body);
    if (!response) {
      res.writeHead(202);
      res.end();
      return;
    }
    deps.sendJson(res, 200, response);
  }

  return async function handleStitchLoopRoutes(
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    method: string,
  ): Promise<boolean> {
    const path = url.pathname;
    const externalNormalize = /^\/api\/loopx\/goals\/([^/]+)\/suggestions\/external-normalize$/.exec(path);
    const scoped = /^\/api\/loopx\/goals\/([^/]+)\/surface\/(generate|events)$/.exec(path);
    const isGoal = path === GOAL_PREFIX || path.startsWith(`${GOAL_PREFIX}/`);
    const isLoop = path === LOOP_PREFIX || path.startsWith(`${LOOP_PREFIX}/`);
    const isMcp = path === MCP_PATH;
    if (!externalNormalize && !scoped && !isGoal && !isLoop && !isMcp) return false;
    try {
      if (externalNormalize) {
        if (method !== 'POST') throw new HttpError(405, 'method not allowed');
        const goalId = decodeSegment(externalNormalize[1], 'goalId');
        if (!isValidSuggestionGoalId(goalId)) throw new HttpError(400, 'goalId must be a safe Core identifier');
        const body = await deps.readJson(req);
        if (!isObject(body)) throw new HttpError(400, 'request body must be an object');
        if (
          (body.goal_id !== undefined && body.goal_id !== goalId)
          || (body.goalId !== undefined && body.goalId !== goalId)
        ) {
          throw new HttpError(403, 'Cross-Goal suggestion normalization denied');
        }
        if (!Array.isArray(body.items) || body.items.length > MAX_EXTERNAL_BATCH_INPUT_ITEMS) {
          throw new HttpError(400, `items must be an array of at most ${MAX_EXTERNAL_BATCH_INPUT_ITEMS} entries`);
        }
        const normalized = normalizeExternalSuggestionBatch({
          goal_id: goalId,
          items: body.items,
          ...(typeof body.max_candidates === 'number' && Number.isSafeInteger(body.max_candidates)
            ? { max_candidates: body.max_candidates }
            : {}),
        });
        deps.sendJson(res, 200, { ok: true, ...normalized });
      } else if (scoped) {
        const goalId = decodeSegment(scoped[1], 'goalId');
        if (scoped[2] === 'events') {
          if (method !== 'GET') throw new HttpError(405, 'method not allowed');
          requireLoopService(deps.loops);
          deps.surfaceEvents(req, res, goalId);
        } else {
          await handleGoal(req, res, url, method, { goalId, action: 'generate' });
        }
      } else if (isMcp) {
        await handleMcp(req, res, url, method);
      } else if (path === GOAL_PREFIX && method === 'GET' && url.searchParams.has('goal_id')) {
        const ids = [...new Set(url.searchParams.getAll('goal_id'))];
        if (ids.length > 40) throw new HttpError(400, 'Too many Goal IDs');
        const loops = requireLoopService(deps.loops);
        const goals = ids.map(id => ({ goalId: id, ...loops.goalActivity(validateSegment(id, 'goalId')) }));
        deps.sendJson(res, 200, { goals });
      } else if (isGoal) {
        const parsed = parseGoalPath(path)!;
        await handleGoal(req, res, url, method, parsed);
      } else {
        const parsed = parseStitchLoopPath(path)!;
        await handleLoops(req, res, url, method, parsed);
      }
      return true;
    } catch (error) {
      if (res.headersSent) return true;
      const status = error instanceof HttpError
        ? error.status
        : error instanceof GoalSurfaceValidationError ? 400 : 500;
      if (status >= 500) console.error('[stitch-loops]', error);
      deps.sendJson(res, status, {
        ok: false,
        ...(error instanceof HttpError && error.details ? error.details : {}),
        error: messageOf(error),
      });
      return true;
    }
  };
}
