import type { ExtensionManifest, ExtensionState, Permission } from '@calli/extension-api';
import { Api, ApiError, type FolderListing, type MachineUsageReport, type SearchHit, type TextFile, type Thread, type ThreadOutputs, type UsagePoint, type UsageTokens, type VideoRef } from '../api';
import { bind, type A2UIComponent, type A2UISurfaceSpec, type GoalSurfaceDataModel, type GoalSurfaceDocument, type GoalSurfaceEnvelope, type GoalSurfaceStage } from '../a2ui/goal-surface';
import { BUILTIN_MANIFESTS } from '../extensions/catalog';
import type { DemoData } from './data';
import { t } from '../i18n';

/**
 * What the demo cannot do. `write` is set for anything that would change something: the page
 * answers that by asking to connect. A read the demo has nothing for is quiet.
 */
export class DemoError extends Error {
  constructor(readonly write: boolean) {
    super(write ? t('demo.needsHub') : t('demo.notInDemo'));
  }
}

/** Waits for the signal, then settles; an aborted wait is how a demo stream ends. */
const untilAborted = (signal: AbortSignal) =>
  new Promise<void>((resolve) => {
    if (signal.aborted) resolve();
    else signal.addEventListener('abort', () => resolve(), { once: true });
  });

/**
 * The client of the made-up workspace. Reads come from the demo data, loaded on first use so a
 * connected page never downloads it; writes are refused with a DemoError. Nothing goes over the
 * network.
 */
export class DemoApi extends Api {
  override readonly demo = true;
  private data: Promise<DemoData> | null = null;

  constructor(private readonly load: () => Promise<DemoData> = () => import('./data').then((m) => m.demoData())) {
    super('');
  }

  override async generateGoalSurface(..._args: Parameters<Api['generateGoalSurface']>): Promise<never> {
    throw new DemoError(true);
  }

  private workspace(): Promise<DemoData> {
    return (this.data ??= this.load());
  }

  protected override async send<T>(method: string, url: string, body?: unknown, _opts: { keepalive?: boolean } = {}): Promise<T> {
    const extensions = this.extensionAnswer(method, url, body);
    if (extensions !== undefined) return structuredClone(extensions) as T;
    const surfaces = this.goalSurfaceAnswer(method, url);
    if (surfaces !== undefined) return structuredClone(surfaces) as T;
    const data = await this.workspace();
    const answer = route(data, method, url, body);
    if (answer === undefined) throw new DemoError(method !== 'GET');
    // A copy, so a page that changes what it was given cannot change the demo under it.
    return structuredClone(answer) as T;
  }

  /**
   * Extensions can be tried in the demo: the catalog is the one the page ships with, and what is
   * installed is kept on this page only, so the board can be seen on the made-up threads.
   */
  private readonly installed = new Map<string, { enabled: boolean; granted: Permission[]; at: string }>();

  private extensionAnswer(method: string, url: string, body: unknown): unknown {
    const parts = new URL(url, 'http://demo').pathname.split('/').filter(Boolean).slice(1);
    if (parts[0] !== 'extensions') return undefined;
    const state = (m: ExtensionManifest): ExtensionState => {
      const r = this.installed.get(m.id);
      return { manifest: m, source: 'builtin', installed: Boolean(r), enabled: Boolean(r?.enabled), granted: r?.granted ?? [], installedAt: r?.at ?? null, updatedAt: r?.at ?? null };
    };
    if (method === 'GET' && !parts[1]) return BUILTIN_MANIFESTS.map(state);
    const m = BUILTIN_MANIFESTS.find((x) => x.id === parts[1]);
    if (!m) throw new ApiError(t('demo.notInDemo'), {}, 404);
    const at = new Date().toISOString();
    if (method === 'GET' && parts[2] === 'memory' && parts[3] === 'sources') {
      const r = this.installed.get(m.id);
      if (!r?.enabled || !r.granted.includes('memory.read')) throw new ApiError(t('demo.notInDemo'), {}, 403);
      return [];
    }
    if (method === 'POST' && parts[2] === 'install' && !parts[3]) {
      const granted = (body as { granted?: unknown } | undefined)?.granted;
      const exact = Array.isArray(granted) && granted.length === m.permissions.length && m.permissions.every((p) => granted.includes(p));
      if (!exact) throw new ApiError(t('demo.notInDemo'), {}, 400);
      this.installed.set(m.id, { enabled: true, granted: [...m.permissions], at });
      return state(m);
    }
    if (method === 'PATCH' && !parts[2]) {
      const r = this.installed.get(m.id);
      if (!r) throw new ApiError(t('demo.notInDemo'), {}, 409);
      this.installed.set(m.id, { ...r, enabled: (body as { enabled?: unknown } | undefined)?.enabled === true, at });
      return state(m);
    }
    if (method === 'DELETE' && !parts[2]) {
      this.installed.delete(m.id);
      return null;
    }
    return undefined;
  }

  /**
   * The made-up workspace's Goal surfaces and monitoring loops. Reads come from the fixtures; a write
   * is left for `send` to refuse, like every other change, because a real loop would run probes
   * and spend quota. A Goal the fixtures have no surface for answers 404, as a hub without one does.
   */
  private goalSurfaceAnswer(method: string, url: string): unknown {
    if (method !== 'GET') return undefined;
    const { pathname, searchParams: q } = new URL(url, 'http://demo');
    const parts = pathname.split('/').filter(Boolean).slice(1); // without the leading "api"
    if (parts[0] !== 'loopx') return undefined;
    if (parts[1] === 'goal-surfaces' && parts.length === 3) {
      const document = demoGoalSurface(decodeURIComponent(parts[2]), q.get('stage'));
      if (!document) throw new ApiError(t('demo.notInDemo'), {}, 404);
      return document;
    }
    if (parts[1] === 'stitch-loops' && parts.length <= 3) {
      const loops = demoStitchLoops();
      if (parts.length === 3) {
        const loop = loops.find((item) => item.id === decodeURIComponent(parts[2]));
        if (!loop) throw new ApiError(t('demo.notInDemo'), {}, 404);
        return { ok: true, loop, activeCycle: loop.cycle, history: [loop.cycle], memory: loop.memory };
      }
      return { ok: true, loops: loops.filter((loop) => !q.get('goalId') || loop.goalId === q.get('goalId')) };
    }
    return undefined;
  }

  override stream<T>(_path: string, _onEvent: (ev: T) => void, signal: AbortSignal): Promise<void> {
    // Nothing ever happens in the demo. Settling only once aborted keeps callers from reconnecting.
    return untilAborted(signal);
  }

  override uploadVideo(_threadId: string, _file: File): Promise<VideoRef> {
    return Promise.reject(new DemoError(true));
  }

  override async threadFile(_threadId: string, path: string): Promise<Blob> {
    const { demoPicture } = await import('./data');
    const picture = demoPicture(path);
    if (!picture) throw new DemoError(false);
    return new Blob([picture], { type: 'image/svg+xml' });
  }

  /** A page the demo wrote: a small stand-in with its name, served the way a signed link would be. */
  override async previewLink(_threadId: string, path: string): Promise<{ url: string }> {
    const { demoPicture } = await import('./data');
    const picture = demoPicture(path);
    const name = path.split('/').pop() ?? path;
    // The demo's stand-in page is written by an agent, not by the interface, so it stays in the
    // demo's own words: a real hub serves the page the agent left in the thread's folder.
    const page = picture ?? `<!doctype html><html lang="en"><head><meta charset="utf-8"><title>${name}</title></head><body style="font:16px/1.6 system-ui,sans-serif;margin:0;padding:40px;color:#1f1e1c;background:#f8f6f1"><h1 style="margin:0 0 8px;font-size:22px">${name}</h1><p style="margin:0;color:#6d6a63">Example page: in a real hub this is the page the agent wrote into the thread's folder.</p></body></html>`;
    const type = picture ? 'image/svg+xml' : 'text/html';
    return { url: `data:${type};charset=utf-8,${encodeURIComponent(page)}` };
  }

  override attachment(_threadId: string, _attachmentId: string): Promise<Blob> {
    return Promise.reject(new DemoError(false));
  }
}

/** What a thread with nothing to show is answered with: an overview that exists but is empty. */
const NO_OUTPUTS: ThreadOutputs = { changes: { files: [], added: 0, removed: 0, total: 0 }, images: [], files: [], seq: 0 };

/** The demo's answer to one request, or undefined when it has none. Exported for the tests. */
export function route(data: DemoData, method: string, url: string, body?: unknown): unknown {
  const { pathname, searchParams: q } = new URL(url, 'http://demo');
  const parts = pathname.split('/').filter(Boolean).slice(1); // without the leading "api"
  const thread = (id: string) => data.threads.find((t) => t.id === id);

  if (method === 'PATCH' && parts[0] === 'threads' && parts.length === 2) {
    // Opening a thread marks it read. That much is kept here, so the dot goes away as it would.
    const t = thread(parts[1]);
    const patch = (body ?? {}) as Partial<Thread>;
    if (!t || Object.keys(patch).join() !== 'unread') return undefined;
    t.unread = Boolean(patch.unread);
    return t;
  }
  if (method !== 'GET') return undefined;

  const path = parts.join('/');
  switch (path) {
    case 'agents':
      return data.agents;
    case 'agents/discover':
    case 'agents/accounts/discover':
    case 'agents/supported':
    case 'hosts':
      return [];
    case 'config':
      return data.config;
    case 'threads':
      return q.get('archived') ? [] : data.threads;
    case 'sections':
      return data.sections;
    case 'todos':
      return data.todos;
    case 'schedules':
      return data.schedules;
    case 'worktree-options':
      return { available: false };
    case 'search':
      return search(data, q.get('q') ?? '');
    case 'activity':
      return { days: data.activity };
    case 'machine-usage':
      return demoMachineUsage(q);
    case 'steward/ledger':
      return {
        revision: 'demo',
        generatedAt: new Date().toISOString(),
        ledgerCapture: true,
        sourceHealth: { workbenchThreads: { status: 'ok', itemCount: data.threads.length }, localSessions: { status: 'unavailable', reason: 'demo' } },
        coverage: { workbenchThreads: 'complete', localSessions: 'unavailable' },
        counts: { running: 0, needs_user: 0, blocked: 0, idle_open: data.threads.length, done_recent: 0 },
        items: data.threads.map(th => ({
          id: `thread:${th.id}`, kind: 'workbench_thread' as const, phase: 'idle_open' as const,
          title: th.title, agent: th.agent, cwd: th.cwd, updatedAt: th.updatedAt,
          goalId: null, goalTitle: null, summary: null, chainIds: [th.id],
          jumpTarget: { kind: 'thread' as const, threadId: th.id },
        })),
        nextCursor: null,
      };
    case 'steward/sessions/find': {
      const needle = (q.get('q') ?? '').trim().toLowerCase();
      return {
        query: q.get('q') ?? '',
        revision: 'demo',
        indexStatus: 'ready',
        sourceHealth: { workbenchThreads: { status: 'ok', itemCount: data.threads.length }, localSessions: { status: 'unavailable', reason: 'demo' } },
        hits: data.threads
          .filter(th => !needle || th.title.toLowerCase().includes(needle) || th.cwd.toLowerCase().includes(needle))
          .map(th => ({
            id: `thread:${th.id}`, kind: 'workbench_thread' as const, title: th.title, agent: th.agent, cwd: th.cwd,
            updatedAt: th.updatedAt, phase: 'idle_open' as const, goalId: null, snippet: th.title,
            jumpTarget: { kind: 'thread' as const, threadId: th.id },
          })),
      };
    }
  }

  if (parts[0] === 'agents' && parts.length === 3) {
    if (parts[2] === 'models') return data.models[parts[1]] ?? [];
    if (parts[2] === 'commands') return [];
  }
  if (parts[0] === 'schedules' && parts[2] === 'runs') {
    const run = data.schedules.find((s) => s.id === parts[1])?.lastRun;
    return run ? [run] : [];
  }
  if (parts[0] === 'threads' && parts[1]) {
    const t = thread(parts[1]);
    if (!t) return undefined;
    const events = data.events[t.id] ?? [];
    switch (parts[2]) {
      case undefined:
        return t;
      case 'system-prompt':
        return data.systemPrompts[t.id] ?? undefined;
      case 'trace':
        return data.traces[t.id] ?? undefined;
      case 'stats':
        return data.stats[t.id] ?? undefined;
      case 'events': {
        const after = Number(q.get('after') ?? 0);
        const before = Number(q.get('before') ?? Infinity);
        return events.filter((ev) => ev.seq > after && ev.seq < before);
      }
      case 'coordination':
        return data.coordinations[t.id] ?? null;
      case 'outputs':
        return data.outputs[t.id] ?? NO_OUTPUTS;
      case 'history': {
        // The one change row opens each of its turns' diffs; the demo reads them from the very
        // tool events the made-up thread ran.
        if (parts[3] !== 'detail') return undefined;
        const turn = q.get('turn') ?? '';
        const id = Number(q.get('id'));
        const start = events.find((ev) => ev.turnId === turn && ev.type === 'tool.start' && ev.data.id === id);
        return start ? { version: Number(q.get('version') ?? 1), content: start.data.content ?? null, nextCursor: null } : undefined;
      }
      case 'fork-options':
        return { worktree: { available: false } };
      case 'tree': {
        const at = q.get('path') ?? '';
        const entries = data.folders[`${t.cwd}:${at}`];
        return entries ? ({ root: t.cwd, path: at, entries, truncated: false } satisfies FolderListing) : undefined;
      }
      case 'text': {
        const at = q.get('path') ?? '';
        const text = data.files[`${t.cwd}:${at}`];
        return text === undefined ? undefined : ({ root: t.cwd, path: at, size: text.length, text, truncated: false } satisfies TextFile);
      }
      case 'find': {
        const words = (q.get('q') ?? '').toLowerCase().split(/\s+/).filter(Boolean);
        const paths = Object.keys(data.files)
          .filter((key) => key.startsWith(`${t.cwd}:`))
          .map((key) => key.slice(t.cwd.length + 1))
          .filter((p) => words.every((w) => p.toLowerCase().includes(w)));
        return { root: t.cwd, paths, truncated: false };
      }
    }
  }
  return undefined;
}

/** The demo machine's made-up usage: a day-shaped curve with an offline night and idle steps, so
 *  the machines tab has something to read. Every step's value is seeded by the step itself, so a
 *  poll keeps the past where it was. Shares stay unfiltered whatever the query filters. */
function demoMachineUsage(q: URLSearchParams): MachineUsageReport {
  const asked = Number(q.get('hours'));
  const hours: 1 | 24 | 168 = asked === 1 || asked === 168 ? asked : 24;
  const step = hours === 1 ? 60 : hours === 24 ? 600 : 3600;
  const modelFilter = q.get('model');
  // An empty launcher (a session the hub did not start) travels as `-`, the daemon's convention.
  const launcherFilter = q.get('launcher');
  const wanted = (model: string, launcher: string) =>
    (!modelFilter || model === modelFilter) && (launcherFilter === null || (launcherFilter === '-' ? '' : launcherFilter) === launcher);
  const models = [{ name: 'opus', share: 0.4 }, { name: 'sonnet', share: 0.6 }];
  const launchers = [{ name: 'claude', share: 0.5 }, { name: 'codex', share: 0.3 }, { name: '', share: 0.2 }];
  const noise = (n: number) => { const x = Math.sin(n * 12.9898) * 43758.5453; return x - Math.floor(x); };
  const zero = (): UsageTokens => ({ input: 0, cacheWrite: 0, cacheRead: 0, output: 0, replies: 0 });
  const total = zero();
  const byModel = new Map(models.map(m => [m.name, { name: m.name, ...zero() }]));
  const byLauncher = new Map(launchers.map(l => [l.name, { name: l.name, ...zero() }]));
  // The four kinds' share of a row's tokens: cache-heavy, the way a long agent day looks.
  const split: Array<[keyof UsageTokens, number]> = [['input', 0.26], ['output', 0.07], ['cacheWrite', 0.11], ['cacheRead', 0.56]];

  const stepMs = step * 1000;
  const now = Math.floor(Date.now() / stepMs) * stepMs;
  const start = now - (hours * 3_600_000 - stepMs);
  const points: UsagePoint[] = [];
  for (let at = start; at <= now; at += stepMs) {
    const index = at / stepMs;
    const point: UsagePoint = { t: at / 1000, ...zero(), gap: true };
    const hour = new Date(at).getHours();
    // The machine was off overnight — ten minutes ago, within the hour view.
    const offline = hours === 1 ? now - at >= 40 * 60_000 && now - at < 50 * 60_000 : hour >= 1 && hour < 7;
    if (!offline) {
      point.gap = false;
      const day = hour >= 10 && hour < 20 ? 1 : 0.35;
      const volume = 5_000 * (step / 60) * day * (0.3 + 1.4 * noise(index));
      for (const model of models) for (const launcher of launchers) {
        const row = volume * model.share * launcher.share * (noise(index * 3 + model.share * 10 + launcher.share * 7) < 0.25 ? 0 : 1);
        if (!row) continue;
        const count = Math.max(1, Math.round(row / 9_000));
        for (const into of [byModel.get(model.name)!, byLauncher.get(launcher.name)!, ...wanted(model.name, launcher.name) ? [point, total] : []]) {
          for (const [kind, share] of split) into[kind] += row * share;
          into.replies += count;
        }
      }
    }
    points.push(point);
  }
  const round = (u: UsageTokens): UsageTokens => ({
    input: Math.round(u.input), cacheWrite: Math.round(u.cacheWrite), cacheRead: Math.round(u.cacheRead),
    output: Math.round(u.output), replies: Math.round(u.replies),
  });
  const shares = (map: Map<string, UsageTokens & { name: string }>) => [...map.values()]
    .map(share => ({ name: share.name, ...round(share) }))
    .filter(share => share.input + share.cacheWrite + share.cacheRead + share.output > 0)
    .sort((a, b) => (b.input + b.cacheWrite + b.cacheRead + b.output) - (a.input + a.cacheWrite + a.cacheRead + a.output));
  return {
    hours, step, total: round(total),
    points: points.map(point => ({ t: point.t, gap: point.gap, ...round(point) })),
    models: shares(byModel), launchers: shares(byLauncher),
  };
}

/** Turns in which the words were said: what the user asked and what came back. */
function search(data: DemoData, query: string): SearchHit[] {
  const needle = query.trim().toLowerCase();
  if (!needle) return [];
  const hits: SearchHit[] = [];
  for (const t of data.threads) {
    const said = new Map<string, { role: SearchHit['role']; text: string; ts: string }>();
    for (const ev of data.events[t.id] ?? []) {
      if (!ev.turnId) continue;
      if (ev.type === 'turn.started') said.set(`${ev.turnId}:user`, { role: 'user', text: String(ev.data.text ?? ''), ts: ev.ts });
      if (ev.type === 'message.delta') {
        const key = `${ev.turnId}:assistant`;
        const prev = said.get(key);
        said.set(key, { role: 'assistant', text: (prev?.text ?? '') + String(ev.data.text ?? ''), ts: ev.ts });
      }
    }
    for (const [key, { role, text, ts }] of said) {
      const at = text.toLowerCase().indexOf(needle);
      if (at < 0) continue;
      const snippet = text.slice(Math.max(0, at - 30), at + needle.length + 60);
      hits.push({ threadId: t.id, turnId: key.slice(0, key.lastIndexOf(':')), role, ts, snippet, title: t.title, agent: t.agent, cwd: t.cwd, archived: false });
    }
  }
  return hits;
}

// ---------------------------------------------------------------------------------------
// Goal surfaces and monitoring loops of the made-up workspace.
//
// Four Goals, each showing a different state the surface can be in: one with a saved surface for
// every stage, a research Goal built from hypotheses and a comparison table, one whose telemetry
// is down, and one whose saved surface the catalog refuses. Every number and name is invented.
// ---------------------------------------------------------------------------------------

const OBSERVED_AT = '2026-12-09T10:40:00Z';

/**
 * A saved layout: the given components as a tree under one root. A component another one already
 * places is left where it is, so every component sits in the tree exactly once.
 */
function surface(goalId: string, stage: GoalSurfaceStage, components: A2UIComponent[]): A2UISurfaceSpec {
  const placed = new Set(components.flatMap((component) => ('children' in component ? component.children ?? [] : [])));
  return {
    version: 'a2ui/0.9', surfaceId: `demo-${goalId}-${stage}`, catalogId: 'loopx-workbench-v0', rootId: 'root',
    components: [{ id: 'root', type: 'Stack', children: components.filter((component) => !placed.has(component.id)).map((component) => component.id) }, ...components],
  };
}

const metricCard = (id: string, pointer: '/metric' | '/secondaryMetric', reading: 'current' | 'after'): A2UIComponent => ({
  id, type: 'MetricCard',
  label: bind(`${pointer}/label`), value: bind(`${pointer}/${reading}`), unit: bind(`${pointer}/unit`), target: bind(`${pointer}/target`),
  direction: bind(`${pointer}/direction`),
  delta: bind(`${pointer}/${reading === 'current' ? 'delta' : 'afterDelta'}`), freshness: bind(`${pointer}/freshness`),
  sparkline: bind(`${pointer}/${reading === 'current' ? 'history' : 'watchHistory'}`), observedAt: bind(`${pointer}/observedAt`),
  note: bind(`${pointer}/reason`),
});
const trendChart = (id: string, history: 'history' | 'watchHistory'): A2UIComponent => ({
  id, type: 'TrendChart', points: bind(`/metric/${history}`), target: bind('/metric/target'), unit: bind('/metric/unit'),
  direction: bind('/metric/direction'), freshness: bind('/metric/freshness'), note: bind('/metric/reason'),
});

const checkoutModel = (stage: GoalSurfaceStage): GoalSurfaceDataModel => ({
  goal: {
    id: 'demo-checkout', title: 'Recover mobile checkout conversion', stage, kind: 'Product Loop',
    sinceDelta: 'Two high-confidence findings in the last 24 hours. One direction is waiting for a decision.',
  },
  metric: {
    label: 'Checkout conversion', current: 3.42, after: 4.16, unit: '%', target: 4.2, direction: 'higher_is_better',
    delta: '-0.38pp in 7 days', afterDelta: '+0.74pp since start', freshness: 'fresh',
    history: [3.85, 3.79, 3.71, 3.62, 3.55, 3.48, 3.42], watchHistory: [3.85, 3.62, 3.42, 3.91, 4.08, 4.16], observedAt: OBSERVED_AT,
  },
  secondaryMetric: {
    label: 'Address step bounce rate', current: 18.4, unit: '%', target: 10, direction: 'lower_is_better',
    delta: '+4.9pp in 7 days', freshness: 'fresh', history: [13.5, 13.8, 14.2, 15.6, 16.9, 18.4], observedAt: OBSERVED_AT,
  },
  evidence: [
    {
      id: 'ev-1', source: 'probe:funnel', severity: 'high', observedAt: OBSERVED_AT,
      title: 'Mobile checkout step 2 bounces 18.4% of sessions',
      detail: '12,480 sessions. The pay button stays disabled while address lookup takes longer than 800ms.',
    },
    {
      id: 'ev-2', source: 'probe:errors', severity: 'medium', observedAt: OBSERVED_AT,
      title: 'PlacesAutocompleteTimeout 412 times in 24 hours',
      detail: 'Concentrated on throttled mobile networks, where the timeout blocks the form submit state.',
    },
  ],
  selectedSolutionId: 'sol-a',
  solutions: [
    {
      id: 'sol-a', title: 'Non-blocking address lookup with an 800ms fallback to manual entry',
      summary: 'Keeps the pay button enabled and fills the postcode in the background.',
      risk: 'low', scope: '3 files, about 85 lines', recommended: true,
      tradeoffs: ['Low rollback risk: the change is contained', 'Leaves the payment gateway alone, so the effect is attributable within a day'],
    },
    {
      id: 'sol-b', title: 'Express wallet checkout on a single page',
      summary: 'Returning customers skip the address form and pay in one step.',
      risk: 'medium', scope: '9 files, about 340 lines',
      tradeoffs: ['Higher ceiling, about +1.1pp', 'Needs a full payment regression pass'],
    },
    {
      id: 'sol-c', title: 'Split slow-request telemetry by region only',
      summary: 'Narrows down where the timeouts come from before changing the flow.',
      risk: 'low', scope: '2 files, about 30 lines',
      tradeoffs: ['No product risk', 'Does not move conversion this cycle'],
    },
  ],
  visual: {
    beforeTitle: 'Current', beforeTag: 'Blocked for 2.4s', beforeTone: 'danger',
    beforeRows: [['Shipping address', 'Looking up'], ['Postcode', 'Waiting'], ['Pay button', 'Disabled']],
    beforeCta: 'Pay now (waiting for validation)',
    afterTitle: 'With the fallback', afterTag: 'Ready at once', afterTone: 'positive',
    afterRows: [['Shipping address', 'Manual entry ready'], ['Postcode', '100080'], ['Pay button', 'Enabled']],
    afterCta: 'Pay now',
  },
  pr: {
    number: 419, url: 'https://example.com/storefront/pull/419', branch: 'loop/checkout/nonblocking-address',
    stats: '3 files, +74 / -19', testReport: '22 of 22 passed; the mobile checkout regression ran with 0 timeouts', testStatus: 'passed',
    lines: [
      { t: 'hunk', s: '@@ -68,7 +68,9 @@ export function CheckoutAddressStep() {' },
      { t: 'ctx', s: '  const autocomplete = useAddressAutocomplete(query);' },
      { t: 'del', s: '- const blocked = autocomplete.loading || !autocomplete.verified;' },
      { t: 'add', s: '+ const { timedOut } = useAddressAutocomplete(query, { timeoutMs: 800 });' },
      { t: 'add', s: '+ const canSubmit = hasRequiredAddressFields(form);' },
      { t: 'del', s: '- return <PayButton disabled={blocked} />;' },
      { t: 'add', s: '+ return <PayButton disabled={!canSubmit} fallback={timedOut} />;' },
    ],
  },
  checklist: [
    { id: 'c1', text: 'The weak-network regression covers the 800ms fallback', owner: 'Sandbox', done: true },
    { id: 'c2', text: 'The pull request description carries no local paths', owner: 'Publish check', done: true },
    { id: 'c3', text: 'Review the diff and merge', owner: 'You', done: false },
  ],
  memory: [
    { id: 'mem-1', verdict: 'improved', createdAt: '2026-12-08T09:00:00Z', text: 'Non-blocking address lookup (pull request 419): mobile checkout conversion 3.42% to 4.16%, bounce rate down 7.8pp.' },
    { id: 'mem-2', verdict: 'neutral', createdAt: '2026-11-28T09:00:00Z', text: 'Larger coupon contrast (pull request 389): conversion moved 0.04pp, inside the noise.' },
    { id: 'mem-3', verdict: 'inconclusive', createdAt: null, text: 'Express wallet on the first screen: the probe window ended before enough sessions had arrived.' },
  ],
  loop: { id: 'loop-checkout', template: 'custom', autonomyMode: 'propose', state: 'watching', cycleId: 'cycle-7', cycleStage: 'settled' },
});

const checkoutSurfaces: Record<GoalSurfaceStage, A2UISurfaceSpec> = {
  explore: surface('demo-checkout', 'explore', [
    { id: 'banner', type: 'StatusBanner', tone: 'warning', title: 'Locating what pulled checkout conversion down', subtitle: bind('/goal/sinceDelta') },
    { id: 'kpis', type: 'Grid', columns: 2, children: ['metric', 'secondary'] },
    metricCard('metric', '/metric', 'current'),
    metricCard('secondary', '/secondaryMetric', 'current'),
    trendChart('trend', 'history'),
    { id: 'evidence', type: 'EvidenceList', items: bind('/evidence') },
    { id: 'actions', type: 'ActionBar', actions: [{ actionId: 'advance_stage', style: 'primary' }, { actionId: 'run_probe' }] },
  ]),
  decide: surface('demo-checkout', 'decide', [
    { id: 'banner', type: 'StatusBanner', tone: 'warning', title: 'Pick the direction; the build starts in a sandbox afterwards' },
    { id: 'kpis', type: 'Grid', columns: 2, children: ['metric', 'secondary'] },
    metricCard('metric', '/metric', 'current'),
    metricCard('secondary', '/secondaryMetric', 'current'),
    { id: 'visual', type: 'VisualBeforeAfter', data: bind('/visual') },
    { id: 'solutions', type: 'SolutionCompare', items: bind('/solutions'), selectedId: bind('/selectedSolutionId') },
    { id: 'earlier', type: 'Section', title: 'Lessons from earlier cycles', open: false, children: ['memory'] },
    { id: 'memory', type: 'MemoryList', items: bind('/memory') },
  ]),
  review: surface('demo-checkout', 'review', [
    { id: 'banner', type: 'StatusBanner', tone: 'info', title: 'Pull request 419 passed the sandbox checks and waits for your review', subtitle: 'Unit tests and the mobile checkout regression are green. Nothing merges without you.' },
    { id: 'diff', type: 'DiffPreview', pr: bind('/pr') },
    { id: 'checklist', type: 'Checklist', items: bind('/checklist') },
    { id: 'actions', type: 'ActionBar', actions: [{ actionId: 'advance_stage', style: 'primary' }] },
  ]),
  watch: surface('demo-checkout', 'watch', [
    { id: 'banner', type: 'StatusBanner', tone: 'success', title: 'Near the target: the page has settled into a quiet watch', subtitle: 'The last cycle measured +0.74pp. A drop below 3.90% wakes a new cycle.' },
    metricCard('metric', '/metric', 'after'),
    trendChart('trend', 'watchHistory'),
    { id: 'memory', type: 'MemoryList', items: bind('/memory') },
    { id: 'actions', type: 'ActionBar', actions: [{ actionId: 'refresh_reflect' }, { actionId: 'pause_loop' }] },
  ]),
};

const researchModel: GoalSurfaceDataModel = {
  goal: { id: 'demo-research', title: 'Replanning on evidence stalls versus a fixed cadence', stage: 'explore', kind: 'Research', sinceDelta: 'The 48-case run finished; 32 A/B pairs are complete.' },
  metric: {
    label: 'Long-horizon pass rate', current: 64.2, after: 75.6, unit: '%', target: 75, direction: 'higher_is_better',
    delta: 'Baseline 64.2%', afterDelta: '+11.4pp at 28% fewer control-plane tokens', freshness: 'fresh',
    history: [61, 62.5, 64.2, 69.8, 75.6], watchHistory: [61, 64.2, 69.8, 75.6], observedAt: OBSERVED_AT,
  },
  hypotheses: [
    { id: 'H1', status: 'supported', title: 'H1: Replan only when evidence stalls, not every turn', note: 'Replanning on a fixed cadence cost 34% more control-plane tokens and abandoned workable paths early.' },
    { id: 'H2', status: 'testing', title: 'H2: Compressed counter-examples from memory halve repeated mistakes', note: 'A/B run in progress on the 48-case set; 32 of 48 pairs are complete.' },
    { id: 'H3', status: 'refuted', title: 'H3: A 12-field status form each turn improves consistency', note: 'Refuted: the form added context weight and the pass rate fell 3.1pp.' },
  ],
  table: {
    headers: ['Arm', 'Pass rate', 'Control-plane tokens', 'Mean turns', 'Outcome'],
    rows: [
      { cells: ['Baseline, no replanning', '64.2%', '12.4k', '14.2', 'Baseline'] },
      { cells: ['Fixed cadence, every 3 turns', '66.8%', '19.1k (+54%)', '16.8', 'Too costly'] },
      { cells: ['Evidence stall + memory', '75.6% (+11.4pp)', '8.9k (-28%)', '11.4', 'Clear winner'], hl: true },
      { cells: ['Verbose 12-field form', '61.1% (-3.1pp)', '24.6k (+98%)', '17.5', 'Dropped'] },
    ],
  },
  selectedSolutionId: 'res-a',
  solutions: [
    { id: 'res-a', title: 'Converge on the evidence-stall arm and run the final check on the holdout set', summary: 'Freeze the hyper-parameters and verify on cases that were never tuned on.', risk: 'low', scope: '48 holdout cases', recommended: true, tradeoffs: ['The shortest path to a credible result', 'Stays inside the remaining budget'] },
    { id: 'res-b', title: 'Add an ablation over how many memory examples are injected (K = 2, 5, 10)', summary: 'Finds the smallest number of counter-examples that still helps.', risk: 'low', scope: 'One more evaluation round', tradeoffs: ['A firmer conclusion', 'About two more hours of evaluation'] },
  ],
  checklist: [
    { id: 'r1', text: 'Every arm ran on the same base commit and budget window', owner: 'Benchmark runner', done: true },
    { id: 'r2', text: 'Negative results (H3) and unknown costs are kept as recorded', owner: 'Audit', done: true },
    { id: 'r3', text: 'The holdout set never entered the tuning prompts', owner: 'You', done: true },
  ],
  memory: [
    { id: 'rm-1', verdict: 'improved', createdAt: '2026-12-07T09:00:00Z', text: 'Replanning on evidence stalls with memory counter-examples: +11.4pp pass rate at 28% fewer control-plane tokens.' },
    { id: 'rm-2', verdict: 'regressed', createdAt: '2026-12-02T09:00:00Z', text: 'H3: a mandatory long status form each turn adds context weight and lowers the pass rate. Keep state compact.' },
  ],
  loop: null,
};

const researchSurfaces: Record<GoalSurfaceStage, A2UISurfaceSpec> = {
  explore: surface('demo-research', 'explore', [
    { id: 'banner', type: 'StatusBanner', tone: 'info', title: 'A research Goal: the page follows the hypotheses', subtitle: bind('/goal/sinceDelta') },
    { id: 'hypotheses', type: 'HypothesisTree', items: bind('/hypotheses') },
    { id: 'actions', type: 'ActionBar', actions: [{ actionId: 'advance_stage', style: 'primary' }] },
  ]),
  decide: surface('demo-research', 'decide', [
    { id: 'table', type: 'DataTable', title: 'Four arms, one base commit', table: bind('/table') },
    { id: 'solutions', type: 'SolutionCompare', items: bind('/solutions'), selectedId: bind('/selectedSolutionId') },
    { id: 'appendix', type: 'Section', title: 'Hypotheses as written', open: false, children: ['hypotheses'] },
    { id: 'hypotheses', type: 'HypothesisTree', items: bind('/hypotheses') },
  ]),
  review: surface('demo-research', 'review', [
    { id: 'metric', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/after'), unit: bind('/metric/unit'), target: bind('/metric/target'), delta: bind('/metric/afterDelta'), freshness: bind('/metric/freshness') },
    { id: 'table', type: 'DataTable', title: 'Final comparison', table: bind('/table') },
    { id: 'checklist', type: 'Checklist', items: bind('/checklist') },
    { id: 'actions', type: 'ActionBar', actions: [{ actionId: 'advance_stage', style: 'primary' }] },
  ]),
  watch: surface('demo-research', 'watch', [
    { id: 'banner', type: 'StatusBanner', tone: 'success', title: 'Conclusions accepted and archived, including what did not work' },
    { id: 'memory', type: 'MemoryList', items: bind('/memory') },
    { id: 'archive', type: 'Section', title: 'Full experiment matrix', open: false, children: ['table'] },
    { id: 'table', type: 'DataTable', title: 'Baseline', table: bind('/table') },
  ]),
};

/** Telemetry is down: the last two windows produced nothing, and the secondary source is stale. */
const outageDocument: GoalSurfaceDocument = {
  goalId: 'demo-outage',
  stage: 'watch',
  source: 'agent_override',
  updatedAt: OBSERVED_AT,
  surface: surface('demo-outage', 'watch', [
    { id: 'banner', type: 'StatusBanner', tone: 'danger', title: 'Telemetry is down: the readings below are the last ones measured', subtitle: bind('/metric/reason') },
    { id: 'kpis', type: 'Grid', columns: 2, children: ['metric', 'secondary'] },
    metricCard('metric', '/metric', 'current'),
    metricCard('secondary', '/secondaryMetric', 'current'),
    trendChart('trend', 'history'),
  ]),
  dataModel: {
    goal: { id: 'demo-outage', title: 'Keep the image CDN error rate under 0.2%', stage: 'watch', kind: 'Product Loop' },
    metric: {
      label: 'Image error rate', current: null, unit: '%', target: 0.2, direction: 'lower_is_better', delta: null,
      freshness: 'unavailable', history: [0.31, 0.27, 0.24, 0.21, null, null], observedAt: null,
      reason: 'The metrics probe could not reach its source for the last two windows.',
    },
    secondaryMetric: {
      label: 'Cache hit ratio', current: 94.1, unit: '%', target: 95, direction: 'higher_is_better', delta: '-0.6pp',
      freshness: 'stale', history: [95.2, 95, 94.7, 94.4, 94.1], observedAt: '2026-12-08T03:40:00Z',
      reason: 'The last reading is 31 hours old.',
    },
    loop: { id: 'loop-cdn', template: 'latency', autonomyMode: 'observe', state: 'degraded', cycleId: null, cycleStage: 'observing' },
  },
};

/** A saved surface the catalog must refuse: it asks for a component that is not in it. */
const brokenDocument = {
  goalId: 'demo-broken',
  stage: 'explore',
  source: 'agent_override',
  updatedAt: OBSERVED_AT,
  surface: {
    ...surface('demo-broken', 'explore', [{ id: 'banner', type: 'StatusBanner', tone: 'info', title: 'A saved surface that cannot be drawn' }]),
    components: [
      { id: 'root', type: 'Stack', children: ['banner', 'frame'] },
      { id: 'banner', type: 'StatusBanner', tone: 'info', title: 'A saved surface that cannot be drawn' },
      { id: 'frame', type: 'Iframe', src: 'https://example.com/x' },
    ],
  },
  dataModel: { goal: { id: 'demo-broken', title: 'A Goal whose saved surface is refused', stage: 'explore' } },
} as unknown as GoalSurfaceDocument;

/**
 * The daemon refused the layout saved for this Goal and sent one it made, with its reason. What it
 * sends for a Goal that has no loop is the sparsest there is: one metric, and no reading for it.
 */
const refusedDocument = {
  goalId: 'demo-refused',
  stage: 'explore',
  source: 'synthesized',
  validationError: 'Stored surface override was rejected: Component "frame" uses a disallowed type: Iframe',
  dataModel: {
    goal: { id: 'demo-refused', title: 'A Goal whose saved layout the daemon refused', sinceDelta: 'No observations yet', stage: 'explore', kind: 'goal' },
    metric: { label: 'Outcome metric', current: null, unit: '', target: null, direction: 'higher_is_better', delta: 'No telemetry connected', freshness: 'unavailable', history: [] },
    evidence: [], selectedSolutionId: null, solutions: [], checklist: [], hypotheses: [], memory: [], loop: null,
  },
  surface: surface('demo-refused', 'explore', [
    { id: 'banner', type: 'StatusBanner', tone: 'warning', title: 'Grounded observations and open hypotheses', subtitle: bind('/goal/sinceDelta') },
    { id: 'kpis', type: 'Grid', columns: 1, children: ['m1'] },
    {
      id: 'm1', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/current'), unit: bind('/metric/unit'),
      target: bind('/metric/target'), delta: bind('/metric/delta'), freshness: bind('/metric/freshness'), sparkline: bind('/metric/history'),
    },
  ]),
} as unknown as GoalSurfaceDocument;

/** The daemon's answer for a Goal: the layout, the data it binds to, and what it says about the layout. */
const envelope = (document: GoalSurfaceDocument): GoalSurfaceEnvelope => ({ ok: true, ...document, loop: null, activeCycle: null });

/** What the daemon answers for a Goal: the surface saved for `stage`, or for the stage the Goal is in. */
function demoGoalSurface(goalId: string, stage: string | null): GoalSurfaceEnvelope | undefined {
  const stored = (surfaces: Record<GoalSurfaceStage, A2UISurfaceSpec>, model: (at: GoalSurfaceStage) => GoalSurfaceDataModel, current: GoalSurfaceStage): GoalSurfaceEnvelope => {
    const asked = stage as GoalSurfaceStage | null;
    const at = asked && Object.hasOwn(surfaces, asked) ? asked : current;
    return envelope({ goalId, stage: at, surface: surfaces[at], dataModel: model(at), source: 'agent_override', updatedAt: OBSERVED_AT });
  };
  if (goalId === 'demo-checkout') return stored(checkoutSurfaces, checkoutModel, 'decide');
  if (goalId === 'demo-research') return stored(researchSurfaces, () => researchModel, 'explore');
  if (goalId === 'demo-outage') return envelope(structuredClone(outageDocument));
  if (goalId === 'demo-broken') return envelope(structuredClone(brokenDocument));
  if (goalId === 'demo-refused') return envelope(structuredClone(refusedDocument));
  return undefined;
}

/** The loops of the made-up workspace, as the daemon keeps them: one, watching the checkout Goal. */
function demoStitchLoops() {
  const model = checkoutModel('watch');
  const cycle = {
    id: 'cycle-7', goalId: 'demo-checkout', stage: 'settled', createdAt: '2026-12-01T09:00:00Z', updatedAt: OBSERVED_AT,
    suggestion: { title: '', hypothesis: '', expectedImpact: '', findings: [], sources: [] },
    evidence: model.evidence ?? [], solutions: model.solutions ?? [], selectedSolutionId: model.selectedSolutionId ?? null,
    visual: model.visual ?? null, table: model.table ?? null,
  };
  const loop = {
    id: 'loop-checkout', goalId: 'demo-checkout', goalTitle: 'Recover mobile checkout conversion', name: 'Checkout conversion guard',
    template: 'custom', repoPath: '', autonomyMode: 'propose', cadenceMinutes: 360, paused: false, state: 'watching', health: 'watching',
    cycle, cycleHistory: [], memory: [], createdAt: '2026-11-20T09:00:00Z', updatedAt: OBSERVED_AT, lastProbedAt: OBSERVED_AT,
  };
  return [loop];
}
