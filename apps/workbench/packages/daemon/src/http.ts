import type { PushService } from './push.js';
import type { FeishuChat } from './feishu-chat.js';
import { DEFAULT_RULES } from './autotitle.js';
import { createHash, createHmac, timingSafeEqual } from 'node:crypto';
import { createReadStream, existsSync, mkdirSync, readdirSync, rmSync, statSync } from 'node:fs';
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http';
import { connect } from 'node:net';
import { dirname, extname, join, normalize, resolve, sep } from 'node:path';
import { gzipSync } from 'node:zlib';
import type { ApprovalDecision } from './adapters/types.js';
import type { AgentRegistry } from './agents.js';
import type { StoredEvent } from './events.js';
import type { HistoryEvent } from './history.js';
import type { LocalSessions } from './local-sessions.js';
import type { StewardLedgerService } from './steward-ledger.js';
import type { MachineUsageMeter } from './machine-usage.js';
import { refuse, type Desktop } from './desktop.js';
import { HttpError } from './errors.js';
import type { ExtensionHost } from './extension-host.js';
import type { HostRegistry } from './hosts.js';
import { PREVIEW_PICKER } from './preview-picker.js';
import {
  PREVIEW_COOKIE,
  LEGACY_PREVIEW_COOKIES,
  REPORT_PREVIEW_CSP,
  checkGrant,
  cookieValue,
  extractReportHtmlArtifact,
  isValidReportSegmentId,
  makeGrant,
  readPreviewFile,
  reportPreviewScope,
} from './preview.js';
import type { Scheduler } from './scheduler.js';
import { needsRouterReview, type SignalRecord } from './store.js';
import type { TerminalEvent, TerminalManager } from './terminals.js';
import type { ThreadManager } from './threads.js';
import { isWithinWorkdirs } from './workdirs.js';
import { listProjectDirectories } from './project-directories.js';
import { MAX_FILE_BYTES, MAX_VIDEO_BYTES } from './videos.js';
import type { VoiceService } from './voice-service.js';
import { sendToolArtifact } from './borrowing-server.js';
import { PetService } from './pets.js';
import { CoreError, coreJson } from './adapters/loopx/core.js';
import { attachedHandoff, corePath, coreUrl, isStewardUploads, ownerSessionRestriction, proxyToCore } from './adapters/loopx/proxy.js';
import { isLoopxPermission } from './adapters/loopx/binding.js';
import type { LoopxService } from './adapters/loopx/service.js';
import { isLinkTokenScope, linkTokenDenial, LinkTokens, type LinkTokenScope } from './link-tokens.js';
import { todoStages } from './todo-stage.js';
import { teamMessage } from './teams.js';
import type { LoopDiscovery } from './loop-discovery.js';
import type { LoopGoalDraft } from './loop-goal-draft.js';
import type { ProductLoopsService } from './product-loops.js';
import type { SurfaceListener } from './a2ui-goal-surface.js';
import type { GoalSurfaceGenerator } from './goal-surface-generator.js';
import { createStitchLoopRouter, type GoalDetailLoader } from './stitch-loop-routes.js';
import { SESSION_SOURCE_CLASSES, WORKER_SESSION_PROVIDER_ID } from './worker-session-retrieval.js';
import { evaluateRsiSevenDayReflect, parseRsiUnitScopeId, runManualScopedRsiMiner } from './rsi-friction-miner.js';

export interface HttpDeps {
  loopx?: LoopxService;
  loopDiscovery?: LoopDiscovery;
  loopGoalDraft?: LoopGoalDraft;
  /** Local product-loop state and A2UI Goal surfaces. Routes stay available without Core. */
  loops?: ProductLoopsService;
  generator?: GoalSurfaceGenerator;
  /** Best-effort native Goal title/todo/acceptance projection; failures degrade to local data. */
  goalDetailLoader?: GoalDetailLoader;
  /** Optional explicit LoopX Core URL override (defaults to `loopx.coreEndpoint` when attached). */
  coreUrl?: URL;
  push?: PushService;
  feishu?: FeishuChat;
  manager: ThreadManager;
  /** Link tokens for opening a login link (`wl_…`); absent in tests that only exercise the hub token. */
  linkTokens?: LinkTokens;
  /** Agent instances beyond the built-in ones. Optional so simple setups and tests need none. */
  registry?: AgentRegistry;
  /** Web terminals. Optional so deployments and tests can run without them. */
  terminals?: TerminalManager;
  /** This machine's VNC desktop, passed through to the page. Absent on the preview port and in tests without one. */
  desktop?: Desktop;
  /** Other machines this hub shows. Optional so simple setups and tests need none. */
  hosts?: HostRegistry;
  /** Scheduled tasks. Optional so tests can run without one. */
  scheduler?: Scheduler;
  /** LoopX extensions on this machine. Optional so tests can run without them. */
  extensions?: ExtensionHost;
  /** The built-in 自动取名 extension's daemon side, when it ships. */
  autotitle?: import('./autotitle.js').AutoTitle;
  /** This machine's agent sessions that are not threads here. Optional so tests need none. */
  localSessions?: LocalSessions;
  /** Read-only Steward open-work ledger & session lookup across Workbench threads and local sessions. */
  stewardLedger?: StewardLedgerService;
  /** This machine's token usage, metered off the agents' transcripts. */
  machineUsage?: MachineUsageMeter;
  /** Host-owned native voice; absent on deployments that do not provide it. */
  voice?: VoiceService;
  /** The desk's companion and its downloaded frames. Defaults to the one under the LoopX home directory. */
  pets?: PetService;
  /**
   * Requests need no token: the server listens on a socket only this user can open, and a hub
   * reaches it through the local relay client. Such a server shows this machine only, never the machines added to it.
   */
  trusted?: boolean;
  token: string;
  webDir: string | null;
  version: string;
  /**
   * The port previews are served on. The iframe needs an origin of its own: on the app's port it
   * would be either opaque (and the browser would block its subresources) or same-origin with
   * the app (and its pages could reach into it). Null when no preview port could be opened.
   */
  previewPort?: number | null;
  /**
   * Optional explicitly approved external origins (e.g. from LOOPX_WORKBENCH_PREVIEW_ORIGINS)
   * permitted in Workbench preview iframes alongside local loopback dev servers and previewPort.
   */
  previewAllowedOrigins?: readonly string[];
}

const MAX_BODY = 1024 * 1024;
/** Turns can carry images as base64, so they get a larger limit than other requests. */
const MAX_TURN_BODY = 45 * 1024 * 1024;
// Everything that changes what the thread list shows: a thread's state and pending user requests.
const GLOBAL_EVENT_TYPES = new Set([
  'thread.created',
  'thread.updated',
  'turn.started',
  'turn.done',
  'turn.error',
  'approval.request',
  'approval.resolved',
  'input.request',
  'input.resolved',
  'todo.updated',
  'agent.modelsChanged',
  // An account's plan usage moved: what the agent said while answering, or a probe.
  'quota.updated',
  // Not a thread event: written by the extension host's own subscription below, like schedules.changed.
  'extensions.changed',
]);

const MIME: Record<string, string> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
  '.webmanifest': 'application/manifest+json',
  '.woff2': 'font/woff2',
  '.woff': 'font/woff',
  '.ttf': 'font/ttf',
};

/** Constant-time check of a bearer token. Hashing first makes the length comparison safe. */
export function tokenMatches(given: string | undefined, expected: string): boolean {
  if (!given) return false;
  const a = createHash('sha256').update(given).digest();
  const b = createHash('sha256').update(expected).digest();
  return timingSafeEqual(a, b);
}

function sendJson(res: ServerResponse, status: number, body: unknown): void {
  const payload = JSON.stringify(body);
  // Thread logs reach megabytes of JSON; a browser that accepts gzip gets many times less to
  // transfer. `res.req` is the request this response belongs to.
  const accepts = String(res.req?.headers['accept-encoding'] ?? '');
  if (accepts.includes('gzip') && payload.length > 1024) {
    const gzipped = gzipSync(payload);
    if (gzipped.length < payload.length) {
      res.writeHead(status, {
        'Content-Type': 'application/json; charset=utf-8',
        'Content-Encoding': 'gzip',
        Vary: 'Accept-Encoding',
        'Cache-Control': 'no-store',
      });
      res.end(gzipped);
      return;
    }
  }
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Content-Length': Buffer.byteLength(payload),
    'Cache-Control': 'no-store',
  });
  res.end(payload);
}

function sendError(res: ServerResponse, err: unknown): void {
  if (err instanceof HttpError) {
    sendJson(res, err.status, { ...err.details, error: err.message });
    return;
  }
  const message = err instanceof Error ? err.message : 'internal error';
  console.error('[http]', err);
  sendJson(res, 500, { error: message });
}

async function readJson(req: IncomingMessage, limit = MAX_BODY): Promise<any> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    size += (chunk as Buffer).length;
    if (size > limit) throw new HttpError(413, 'request body too large');
    chunks.push(chunk as Buffer);
  }
  if (chunks.length === 0) return {};
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } catch {
    throw new HttpError(400, 'invalid JSON body');
  }
}

function openSse(res: ServerResponse, privateStream = false): void {
  res.writeHead(200, {
    'Content-Type': 'text/event-stream; charset=utf-8',
    'Cache-Control': privateStream ? 'no-store' : 'no-cache',
    Connection: 'keep-alive',
    'X-Accel-Buffering': 'no',
  });
  res.write(': connected\n\n');
}

function writeEvent(res: ServerResponse, ev: StoredEvent | HistoryEvent): void {
  res.write(`id: ${ev.seq}\nevent: ${ev.type}\ndata: ${JSON.stringify(ev)}\n\n`);
}

/** Terminal frames carry no seq, so they get their own simpler SSE writer. */
function writeTerminalEvent(res: ServerResponse, ev: TerminalEvent): void {
  res.write(`event: ${ev.type}\ndata: ${JSON.stringify(ev)}\n\n`);
}

/**
 * W3C CSP3 `host-part` grammar (`host-char = ALPHA / DIGIT / "-"`): IPv6 bracketed literals
 * such as `[::1]` are not valid CSP `host-source` tokens and are ignored by browsers.
 */
const CSP_EMBEDDABLE_HOST = /^[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*$/;

function parsePreviewHost(hostHeader: string | undefined): string | null {
  if (!hostHeader) return null;
  const trimmed = hostHeader.trim();
  const host = /^([a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*)(?::\d{1,5})?$/.exec(trimmed);
  return host ? host[1]! : null;
}

const LOOPBACK_PREVIEW_FRAME_SOURCES = [
  'http://127.0.0.1:*',
  'https://127.0.0.1:*',
  'http://localhost:*',
  'https://localhost:*',
] as const;

export function normalizePreviewOrigin(raw: string): string | null {
  const trimmed = raw.trim();
  if (!trimmed || /[\s;,'"]/u.test(trimmed)) return null;
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
  if (parsed.username || parsed.password || parsed.search || parsed.hash) return null;
  if (parsed.pathname !== '/' && parsed.pathname !== '') return null;
  if (!parsed.hostname || !CSP_EMBEDDABLE_HOST.test(parsed.hostname)) return null;
  return parsed.origin;
}

export function normalizePreviewOrigins(raw: readonly string[] | string | undefined): string[] {
  const entries = typeof raw === 'string'
    ? raw.split(/[\s,]+/u)
    : Array.isArray(raw)
      ? raw
      : [];
  const seen = new Set<string>();
  for (const entry of entries) {
    const normalized = normalizePreviewOrigin(entry);
    if (normalized) seen.add(normalized);
  }
  return [...seen].sort();
}

/**
 * Strict Content-Security-Policy for the Workbench SPA HTML shell: blocks inline/eval script
 * execution and cross-origin embedding while permitting same-origin assets, blobs, WebSockets,
 * standalone local loopback development previews, the daemon's isolated preview-port origin, and
 * any explicitly configured preview origins in iframes.
 */
export function workbenchSpaCsp(
  hostHeader?: string,
  previewPort?: number | null,
  allowedOrigins?: readonly string[],
): string {
  const frameSources = new Set<string>(["'self'", 'blob:', ...LOOPBACK_PREVIEW_FRAME_SOURCES]);
  if (typeof previewPort === 'number' && Number.isInteger(previewPort) && previewPort > 0 && previewPort <= 65535) {
    const host = parsePreviewHost(hostHeader);
    if (host) {
      frameSources.add(`http://${host}:${previewPort}`);
      frameSources.add(`https://${host}:${previewPort}`);
    }
  }
  for (const origin of normalizePreviewOrigins(allowedOrigins)) {
    frameSources.add(origin);
  }
  return [
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: blob:",
    "media-src 'self' data: blob:",
    "font-src 'self' data:",
    "connect-src 'self' ws: wss:",
    `frame-src ${[...frameSources].join(' ')}`,
    "worker-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
  ].join('; ');
}

function serveStatic(
  req: IncomingMessage,
  res: ServerResponse,
  webDir: string,
  urlPath: string,
  previewPort?: number | null,
  previewAllowedOrigins?: readonly string[],
): void {
  let rel: string;
  try {
    rel = urlPath === '/' ? 'index.html' : decodeURIComponent(urlPath.slice(1));
  } catch {
    res.writeHead(400).end();
    return;
  }
  let file = normalize(join(webDir, rel));
  if (!file.startsWith(webDir + sep) && file !== webDir) {
    res.writeHead(403).end();
    return;
  }
  if (!existsSync(file) || statSync(file).isDirectory()) file = join(webDir, 'index.html'); // SPA fallback
  if (!existsSync(file)) {
    res.writeHead(404).end('web UI not built');
    return;
  }
  // The build gives files under assets/ content-hashed names, so they are safe to cache forever.
  // Everything else — index.html above all — must be revalidated, or a phone keeps running the
  // build it loaded and never even hears about a newer one.
  const immutable = file.startsWith(join(webDir, 'assets') + sep);
  const ext = extname(file);
  const headers: Record<string, string> = {
    'Content-Type': MIME[ext] ?? 'application/octet-stream',
    'Cache-Control': immutable ? 'public, max-age=31536000, immutable' : 'no-cache',
    'X-Content-Type-Options': 'nosniff',
  };
  if (ext === '.html') {
    headers['Content-Security-Policy'] = workbenchSpaCsp(req.headers.host, previewPort, previewAllowedOrigins);
    headers['X-Frame-Options'] = 'DENY';
    headers['Referrer-Policy'] = 'no-referrer';
  }
  res.writeHead(200, headers);
  createReadStream(file).pipe(res);
}

/** How long a signed download link works. Long enough to watch or seek a long video in one sitting. */
const DOWNLOAD_GRANT_S = 6 * 60 * 60;

/**
 * A short-lived signature for one file of one thread, so a `<video>` tag or a save link — neither
 * of which can send an Authorization header — can still fetch it. Tied to the path as well as the
 * thread, so it opens that file and nothing else.
 */
function downloadSignature(secret: string, threadId: string, path: string, exp: number): string {
  return createHmac('sha256', secret).update(`${threadId}\n${path}\n${exp}`).digest('hex');
}

function makeDownloadGrant(secret: string, threadId: string, path: string, now = Date.now()): { exp: number; sig: string } {
  const exp = Math.floor((now + DOWNLOAD_GRANT_S * 1000) / 1000);
  return { exp, sig: downloadSignature(secret, threadId, path, exp) };
}

function checkDownloadGrant(secret: string, threadId: string, path: string, exp: string | null, sig: string | null, now = Date.now()): void {
  const expired = new HttpError(403, 'this download link has expired; open it again from the thread');
  if (!exp || !sig || !/^\d+$/.test(exp) || Number(exp) * 1000 < now) throw expired;
  const want = Buffer.from(downloadSignature(secret, threadId, path, Number(exp)), 'utf8');
  const got = Buffer.from(sig, 'utf8');
  if (want.length !== got.length || !timingSafeEqual(want, got)) throw expired;
}

/**
 * Serves one of a thread's files for downloading or playing. Range requests get a 206 so a video
 * can be seeked and a phone can start before the whole file has arrived; a file sent without one
 * is served whole. `save` (from `?dl=1`) forces the download prompt even for a type the browser
 * would rather open, such as a video or a PDF.
 */
function serveDownload(
  req: IncomingMessage,
  res: ServerResponse,
  file: { path: string; mimeType: string; size: number; name: string },
  save: boolean,
): void {
  // A file name may hold anything a person typed: quotes, a newline, a semicolon. The plain name
  // is stripped to what a header can carry, and the exact one follows as UTF-8 (RFC 5987), which
  // is how browsers keep a Chinese file name intact.
  const plain = file.name.replace(/[^\w.\- ]/g, '_').replace(/["\\]/g, '_') || 'file';
  const utf8 = encodeURIComponent(file.name).replace(/['()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);
  const headers: Record<string, string | number> = {
    'Content-Type': file.mimeType,
    'Accept-Ranges': 'bytes',
    'Content-Disposition': `${save ? 'attachment' : 'inline'}; filename="${plain}"; filename*=UTF-8''${utf8}`,
    'X-Content-Type-Options': 'nosniff',
    // The agent may rewrite the file any minute: what arrives is what is on disk now.
    'Cache-Control': 'private, no-store',
  };

  const range = req.headers.range;
  const match = typeof range === 'string' ? /^bytes=(\d*)-(\d*)$/.exec(range.trim()) : null;
  if (!match) {
    res.writeHead(200, { ...headers, 'Content-Length': file.size });
    createReadStream(file.path).pipe(res);
    return;
  }

  // A suffix range (`-500`) counts back from the end; any other range runs from its start to its
  // end or, with none given, to the last byte.
  const [, startText, endText] = match;
  let start = startText === '' ? file.size - Number(endText) : Number(startText);
  let end = startText === '' || endText === '' ? file.size - 1 : Number(endText);
  start = Math.max(0, start);
  end = Math.min(end, file.size - 1);
  if (!Number.isFinite(start) || !Number.isFinite(end) || start > end || start >= file.size) {
    res.writeHead(416, { 'Content-Range': `bytes */${file.size}` }).end();
    return;
  }
  res.writeHead(206, {
    ...headers,
    'Content-Range': `bytes ${start}-${end}/${file.size}`,
    'Content-Length': end - start + 1,
  });
  createReadStream(file.path, { start, end }).pipe(res);
}

// The network server and private socket share one loop service. Preview has none.
const streamClients = new WeakMap<ProductLoopsService, Map<string, number>>();

export function createHttpServer(deps: HttpDeps): Server {
  const { manager, registry, terminals, desktop, hosts, scheduler, extensions, voice, trusted, token, webDir, version, autotitle, localSessions, machineUsage } = deps;
  const previewAllowedOrigins = normalizePreviewOrigins(deps.previewAllowedOrigins);
  const pets = deps.pets ?? new PetService();
  // Per daemon, permanent owner only. No completed responses or action reads.
  type DirectoryRead = { endpoint: string; deliver?: (value?: unknown) => void };
  const directoryReads = new Map<string, DirectoryRead>();
  const viewers = (deps.loops && streamClients.get(deps.loops)) ?? new Map<string, number>();
  if (deps.loops) streamClients.set(deps.loops, viewers);
  const activeStreamClients = (goalId: string) => viewers.get(goalId) ?? 0;
  const subscribeSurfaces = (goalId: string | undefined, listener: SurfaceListener) => {
    const off = deps.loops?.subscribeSurface(listener, deps.generator);
    // Only explicitly scoped viewers count towards reactive refresh eligibility.
    if (goalId) viewers.set(goalId, activeStreamClients(goalId) + 1);
    return () => {
      if (goalId) {
        const remaining = activeStreamClients(goalId) - 1;
        if (remaining > 0) viewers.set(goalId, remaining);
        else viewers.delete(goalId);
      }
      off?.();
    };
  };
  const stitchLoopRouter = createStitchLoopRouter({
    loops: deps.loops,
    generator: deps.generator,
    activeStreamClients,
    surfaceEvents(req, res, goalId) {
      openSse(res, true);
      finishStream(req, res, subscribeSurfaces(goalId, change => {
        if (change.goalId !== goalId) return;
        const event = change.status === 'ready' || change.status === 'reset' ? 'surface_updated' : 'generation';
        res.write(`event: ${event}\ndata: ${JSON.stringify(change)}\n\n`);
      }));
    },
    goalDetailLoader: deps.goalDetailLoader,
    readJson,
    sendJson,
  });
  const withCurrentRoots = <T>(operation: () => Promise<T>) =>
    manager.dirs ? manager.dirs.withCurrentRoots(operation) : operation();

  const handle = async (req: IncomingMessage, res: ServerResponse): Promise<void> => {
    const url = new URL(req.url ?? '/', 'http://localhost');
    const path = url.pathname;
    const method = req.method ?? 'GET';
    if (path.startsWith('/pets/') && (method === 'GET' || method === 'HEAD') && pets.serve(path, res)) return;
    if (!path.startsWith('/api/')) {
      if (webDir && (method === 'GET' || method === 'HEAD')) {
        return serveStatic(req, res, webDir, path, deps.previewPort, previewAllowedOrigins);
      }
      res.writeHead(404).end();
      return;
    }

    if (path === '/api/preview-bridge.js' && method === 'GET') { res.writeHead(200, { 'Content-Type': 'text/javascript; charset=utf-8', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' }); res.end(PREVIEW_PICKER); return; }
    if (path === '/api/health') return sendJson(res, 200, { ok: true, version });
    // A machine that connects out to this hub, with its own join token rather than the hub's.
    if (path.startsWith('/api/relay/') && hosts && !trusted) return hosts.relay.handle(req, res, path);

    const auth = req.headers.authorization ?? '';
    const bearer = auth.startsWith('Bearer ') ? auth.slice(7) : undefined;
    // One route carries its own auth instead: preview files are fetched by an iframe, which cannot
    // send headers, so it opens with a short-lived signature verified inside the route. A download
    // signed for a `<video>` tag or a save link loses the header the same way and verifies the same.
    const signedFileRoute = /^\/api\/threads\/[^/]+\/files\//.test(path);
    const signedReportPreviewRoute = method === 'GET' && /^\/api\/loopx\/report-preview\/[^/]+\/[^/]+$/.test(path);
    const signedDownloadRoute = /^\/api\/threads\/[^/]+\/download$/.test(path) && url.searchParams.has('sig');
    // A link token (`wl_…`, see LinkTokens) is a scoped temporary credential. It defaults to
    // read-only access and is always barred from host exec/admin/proxy, terminals, desktop VNC,
    // link management, and host home-directory browsing. When one is recognized but dead, the 401
    // says which, so the page can tell an expired link from a mistyped token.
    const isPermanentToken = tokenMatches(bearer, token);
    const link = !isPermanentToken ? (deps.linkTokens?.check(bearer) ?? null) : null;
    const activeLink = link?.ok ? link : null;
    const authed = isPermanentToken || activeLink !== null;
    if (!trusted && !signedFileRoute && !signedReportPreviewRoute && !signedDownloadRoute && !authed) {
      const body: Record<string, string> = { error: 'unauthorized' };
      if (link !== null && !link.ok) body.auth_error = `link_${link.reason}`;
      return sendJson(res, 401, body);
    }

    // What the bearer is: the hub's own token, or a link token with its expiry and scope. Any valid token reads this.
    if (path === '/api/auth/kind' && method === 'GET') {
      if (!authed) return sendJson(res, 401, { error: 'unauthorized' });
      if (isPermanentToken) return sendJson(res, 200, { kind: 'permanent' });
      return sendJson(res, 200, activeLink
        ? { kind: 'link', linkId: activeLink.id, expiresAt: activeLink.expiresAt, scope: activeLink.scope }
        : { kind: 'link' });
    }
    // Single-source preview origin policy matching the SPA Content-Security-Policy frame-src list.
    if (path === '/api/preview-policy' && method === 'GET') {
      return sendJson(res, 200, {
        loopback: true,
        previewPort: typeof deps.previewPort === 'number' && Number.isInteger(deps.previewPort) && deps.previewPort > 0 && deps.previewPort <= 65535
          ? deps.previewPort
          : null,
        allowedOrigins: previewAllowedOrigins,
      });
    }
    // Issuing, listing and revoking link tokens is the permanent token's alone: a link must not
    // extend its own life or mint siblings.
    if (deps.linkTokens && path === '/api/auth/link-tokens') {
      if (!isPermanentToken) return sendJson(res, 403, { error: 'link tokens cannot manage links' });
      if (method === 'POST') {
        const body = await readJson(req).catch(() => ({}));
        const ttlDays = Number((body as { ttlDays?: unknown }).ttlDays ?? 7);
        const rawScope = (body as { scope?: unknown }).scope;
        if (rawScope !== undefined && !isLinkTokenScope(rawScope)) {
          return sendJson(res, 400, { error: 'scope must be read or operator' });
        }
        const scope: LinkTokenScope = rawScope ?? 'read';
        const issued = await deps.linkTokens.issue(Number.isFinite(ttlDays) ? ttlDays : 7, scope);
        return sendJson(res, 200, { token: issued.token, ...issued.record });
      }
      if (method === 'GET') return sendJson(res, 200, { links: deps.linkTokens.list() });
    }
    if (deps.linkTokens && /^\/api\/auth\/link-tokens\/[a-f0-9]+$/.test(path) && method === 'DELETE') {
      if (!isPermanentToken) return sendJson(res, 403, { error: 'link tokens cannot manage links' });
      const revoked = await deps.linkTokens.revoke(path.split('/').pop() ?? '');
      return sendJson(res, 200, { revoked });
    }

    if (activeLink) {
      const denial = linkTokenDenial(activeLink.scope, method, path);
      if (denial) return sendJson(res, 403, { error: denial });
    }


    // Local agent discovery uses the daemon registry and needs no Core workspace snapshot.
    // GET /api/agents
    if (method === 'GET' && path === '/api/agents') {
      res.setHeader('Cache-Control', 'no-store');
      return sendJson(res, 200, await manager.listAgents());
    }

    // GET /api/agents/supported: all agent types supported by the hub
    if (method === 'GET' && path === '/api/agents/supported') {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      return sendJson(res, 200, registry.supported());
    }

    // GET /api/agents/discover: CLIs on PATH that look like another copy of a known agent
    if (method === 'GET' && path === '/api/agents/discover') {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      return sendJson(res, 200, await registry.discover());
    }

    // GET /api/agents/accounts/discover: signed-in accounts of multi-account agents, ready to link
    if (method === 'GET' && path === '/api/agents/accounts/discover') {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      return sendJson(res, 200, await registry.discoverAccounts());
    }

    const route = () => dispatch(req, res, url, { isPermanentToken, isLinkToken: activeLink !== null, linkScope: activeLink?.scope ?? null }, signedReportPreviewRoute);
    // Signed previews validate their own scope before touching files or Core.
    // Downloads acquire current project roots after bearer or file-grant validation.
    const download = method === 'GET' && /^\/api\/threads\/[^/]+\/download$/.test(path);
    if (signedFileRoute || signedReportPreviewRoute || download ||
        ((method === 'GET' || method === 'HEAD') && corePath(path) !== null)) return route();
    return withCurrentRoots(route);
  };

  const dispatch = async (
    req: IncomingMessage,
    res: ServerResponse,
    url: URL,
    authCtx: { isPermanentToken: boolean; isLinkToken: boolean; linkScope: LinkTokenScope | null },
    signedReportPreviewRoute: boolean,
  ): Promise<void> => {
    const path = url.pathname;
    const method = req.method ?? 'GET';
    const browseOptions = authCtx.isLinkToken ? { includeHome: false } : undefined;

    // Local, read-only discovery works even when LoopX Core is unavailable.
    if (path === '/api/loopx/discover' || path === '/api/loopx/discover/dismiss') {
      const discovery = deps.loopDiscovery ?? manager.loopDiscovery;
      if (!discovery) throw new HttpError(503, 'discovery unavailable');
      if (path === '/api/loopx/discover/dismiss' && method === 'POST') {
        const body = await readJson(req);
        return sendJson(res, 200, discovery.dismiss(body?.id));
      }
      if (path === '/api/loopx/discover' && method === 'GET') return sendJson(res, 200, discovery.get(url.searchParams.get('cwd')));
      if (path === '/api/loopx/discover' && method === 'POST') {
        const body = await readJson(req);
        if (!body || typeof body !== 'object' || Array.isArray(body)) throw new HttpError(400, 'invalid discovery body');
        if (body.force !== undefined && typeof body.force !== 'boolean') throw new HttpError(400, 'force must be boolean');
        const result = discovery.start(body.cwd, body.force === true);
        return sendJson(res, result.statusCode, result.status);
      }
      throw new HttpError(405, 'method not allowed');
    }

    // Read-only: a starter or candidate made concrete by the agent configured for loop discovery.
    // Nothing is stored; the static draft comes back whenever the model cannot help.
    if (path === '/api/loopx/goal-draft') {
      if (method !== 'POST') throw new HttpError(405, 'method not allowed');
      const goalDraft = deps.loopGoalDraft ?? manager.loopGoalDraft;
      if (!goalDraft) throw new HttpError(503, 'goal draft unavailable');
      const body = await readJson(req);
      // A browser cancel / dropped connection aborts the in-flight model call; a finished response does not.
      const abort = new AbortController();
      res.on('close', () => { if (!res.writableFinished) abort.abort(); });
      // The connection can already be gone between readJson resolving and attaching the listener.
      // Note: `req.destroyed` is NOT usable here — Node auto-destroys the IncomingMessage once the
      // body stream is fully consumed, even while the keep-alive socket and `res` stay healthy.
      // Check the response and the underlying socket for the real client-gone condition.
      if (res.destroyed || req.socket?.destroyed) abort.abort();
      try {
        return sendJson(res, 200, await goalDraft.draft(body, abort.signal));
      } catch (error) {
        if (abort.signal.aborted || res.destroyed) return; // the caller is gone; nothing to answer
        throw error;
      }
    }

    // Workbench-owned Goal surfaces and product loops precede the Core proxy so they also work
    // when LoopX Core is stopped. Unknown actions fail closed here and never become Core writes.
    if (path === '/api/loopx/rsi-mine' || path === '/api/loopx/rsi-reflect') {
      if (method !== 'POST') throw new HttpError(405, 'method not allowed');
      if (!trusted && !authCtx.isPermanentToken) throw new HttpError(403, 'Owner access required');
      const body = await readJson(req);
      if (!body || typeof body !== 'object' || Array.isArray(body)) throw new HttpError(400, 'invalid request body');
      if (path === '/api/loopx/rsi-reflect') {
        const isNonNegInt = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0;
        const validBase = (w: unknown): boolean => {
          const r = w as Record<string, unknown>;
          return Boolean(w && typeof w === 'object' && !Array.isArray(w) && typeof r.window_id === 'string' &&
            isNonNegInt(r.human_turns) && isNonNegInt(r.compensatory_turns) && r.compensatory_turns <= r.human_turns &&
            (r.window_days === undefined || (isNonNegInt(r.window_days) && r.window_days > 0)));
        };
        const validSample = (w: unknown): boolean => {
          const r = w as Record<string, unknown>;
          return validBase(w) &&
            ['adopted_count', 'dismissed_count', 'deferred_count', 'open_count', 'subtractive_adopted_count', 'seven_day_recurrence_count'].every(k => isNonNegInt(r[k])) &&
            (r.subtractive_adopted_count as number) <= (r.adopted_count as number);
        };
        if (
          typeof body.goal_id !== 'string' || !body.goal_id.trim() ||
          !validBase(body.baseline) || !validSample(body.current) ||
          (body.prior_week !== undefined && body.prior_week !== null && !validSample(body.prior_week))
        ) {
          throw new HttpError(400, 'goal_id and valid integer baseline/current window counts are required');
        }
        return sendJson(res, 200, evaluateRsiSevenDayReflect({
          goal_id: body.goal_id.trim(),
          baseline: body.baseline,
          current: body.current,
          ...(body.prior_week ? { prior_week: body.prior_week } : {}),
        }));
      }
      if (!deps.stewardLedger) throw new HttpError(503, 'steward session retrieval unavailable');
      if (body.budget !== undefined && (typeof body.budget !== 'object' || body.budget === null || Array.isArray(body.budget))) {
        throw new HttpError(400, 'budget must be a JSON object of positive integers');
      }
      if (body.work_unit_kind !== undefined && body.work_unit_kind !== 'todo' && body.work_unit_kind !== 'request') {
        throw new HttpError(400, 'work_unit_kind must be todo or request');
      }
      if (body.allowlisted_providers !== undefined && (!Array.isArray(body.allowlisted_providers) || body.allowlisted_providers.length === 0 ||
          body.allowlisted_providers.some((p: unknown) => typeof p !== 'string' || !p.trim()))) {
        throw new HttpError(400, 'allowlisted_providers must be a non-empty array of strings');
      }
      if (body.allowlisted_source_classes !== undefined && (!Array.isArray(body.allowlisted_source_classes) || body.allowlisted_source_classes.length === 0 ||
          body.allowlisted_source_classes.some((s: unknown) => typeof s !== 'string' || !(SESSION_SOURCE_CLASSES as readonly string[]).includes(s)))) {
        throw new HttpError(400, 'allowlisted_source_classes must be a non-empty array of session source classes');
      }
      let unitScopeId = '';
      let parentThreadId: string | undefined;
      if (body.unit_scope_id !== undefined) {
        const rawScope = typeof body.unit_scope_id === 'string' ? body.unit_scope_id.trim() : '';
        const parsedScope = parseRsiUnitScopeId(rawScope);
        if (!parsedScope) throw new HttpError(400, 'unit_scope_id must be goal:<goalId> or goal:<goalId>:<threadId>');
        unitScopeId = rawScope;
        parentThreadId = parsedScope.threadId;
      }
      const hubOptIn = manager.rsiFrictionMinerEnabled();
      const result = runManualScopedRsiMiner({
        optIn: hubOptIn && body.opt_in === true,
        binding: {
          caller_agent_id: typeof body.caller_agent_id === 'string' ? body.caller_agent_id : 'steward-supervisor',
          goal_id: typeof body.goal_id === 'string' ? body.goal_id : '',
          unit_scope_id: unitScopeId,
          work_unit_id: typeof body.work_unit_id === 'string' ? body.work_unit_id : '',
          work_unit_kind: body.work_unit_kind ?? 'todo',
          allowlisted_providers: body.allowlisted_providers ? body.allowlisted_providers.map((p: string) => p.trim()) : [WORKER_SESSION_PROVIDER_ID],
          ...(body.allowlisted_source_classes ? { allowlisted_source_classes: body.allowlisted_source_classes } : {}),
        },
        observedWindow: typeof body.observed_window === 'string' ? body.observed_window : 'manual_7d_window',
        retrieve: (params) => deps.stewardLedger!.retrieveSession({ role: 'supervisor' }, parentThreadId ? { ...params, parentThreadId } : params),
        ...(body.budget && typeof body.budget === 'object' ? { budget: body.budget } : {}),
      });
      return sendJson(res, result.ok ? 200 : result.status === 'budget_exceeded' ? 429 : 403, result);
    }

    if (await stitchLoopRouter(req, res, url, method)) return;

    // App-port report preview grant: Bearer-authenticated, zero Core mutation, issues a path-scoped
    // cookie for the isolated preview origin.
    if (method === 'GET' && path === '/api/loopx/report-preview-link') {
      const goalId = url.searchParams.get('goal_id');
      const todoId = url.searchParams.get('todo_id');
      if (!isValidReportSegmentId(goalId) || !isValidReportSegmentId(todoId)) {
        throw new HttpError(400, 'invalid goal_id or todo_id');
      }
      if (!deps.previewPort) throw new HttpError(503, 'the preview port is not available on this daemon');
      const host = (req.headers.host ?? '').replace(/:\d+$/, '');
      if (!host) throw new HttpError(400, 'the request names no host');
      const encGoal = encodeURIComponent(goalId);
      const encTodo = encodeURIComponent(todoId);
      const grant = makeGrant(token, reportPreviewScope(goalId, todoId));
      res.setHeader(
        'Set-Cookie',
        `${PREVIEW_COOKIE}=${grant.value}; Path=/api/loopx/report-preview/${encGoal}/${encTodo}; Max-Age=${grant.maxAge}; HttpOnly; SameSite=Lax`,
      );
      return sendJson(res, 200, { url: `http://${host}:${deps.previewPort}/api/loopx/report-preview/${encGoal}/${encTodo}` });
    }

    // Isolated-origin report HTML sandbox: validate signed cookie BEFORE touching Core, enforce
    // strict CSP + size limit, and never inject preview-bridge.js.
    if (signedReportPreviewRoute) {
      const segments = path.split('/').filter(Boolean); // ['api', 'loopx', 'report-preview', goalId, todoId]
      let goalId: string;
      let todoId: string;
      try {
        goalId = decodeURIComponent(segments[3] ?? '');
        todoId = decodeURIComponent(segments[4] ?? '');
      } catch {
        throw new HttpError(400, 'invalid report preview path');
      }
      if (!isValidReportSegmentId(goalId) || !isValidReportSegmentId(todoId)) {
        throw new HttpError(400, 'invalid goal_id or todo_id');
      }
      checkGrant(
        token,
        reportPreviewScope(goalId, todoId),
        cookieValue(req.headers.cookie, PREVIEW_COOKIE)
          ?? LEGACY_PREVIEW_COOKIES.map((name) => cookieValue(req.headers.cookie, name)).find(Boolean),
      );
      const targetCore = deps.coreUrl ?? deps.loopx?.coreEndpoint ?? coreUrl();
      let payload: unknown;
      try {
        payload = await coreJson(
          `/api/chat/report-reviews/${encodeURIComponent(todoId)}?goal_id=${encodeURIComponent(goalId)}`,
          {},
          targetCore,
        );
      } catch (err) {
        if (err instanceof CoreError) {
          throw new HttpError(err.status, err.message, err.code ? { error_code: err.code } : undefined);
        }
        throw err;
      }
      const body = extractReportHtmlArtifact(payload);
      res.writeHead(200, {
        'Content-Type': 'text/html; charset=utf-8',
        'X-Content-Type-Options': 'nosniff',
        'Cache-Control': 'no-store',
        'Content-Security-Policy': REPORT_PREVIEW_CSP,
        'Content-Length': body.length,
      });
      res.end(body);
      return;
    }

    // LoopX core (goals, todos, steward, status): forwarded behind this hub's auth and workdir guard.
    if ((path.startsWith('/api/loopx/agent-handoff/') || path.startsWith('/api/loopx/session-reader/'))
      && (!authCtx.isPermanentToken || (trusted && attachedHandoff(path)?.[2]))) {
      return sendJson(res, 403, { error: 'Owner access required', code: 'handoff_owner' });
    }
    const core = corePath(path);
    if (core !== null) {
      const allowedWorkdirs = Array.isArray(manager.allowedWorkdirs) ? manager.allowedWorkdirs : [];
      const endpoint = deps.coreUrl ?? deps.loopx?.coreEndpoint;
      const options = {
        localOwner: authCtx.isPermanentToken && !trusted,
        stewardOperator: (authCtx.isPermanentToken || authCtx.linkScope === 'operator') && !trusted,
        allowedWorkdirs,
        onGoalTitle: deps.loopx?.syncGoalTitle.bind(deps.loopx),
        observeGoalTitles: deps.loopx?.observeGoalTitles.bind(deps.loopx),
      };
      const key = req.headers['x-loopx-directory-read'];
      if (method !== 'GET' || core !== '/status.json' || url.search || !authCtx.isPermanentToken
        || endpoint?.protocol !== 'http:' || endpoint.hostname !== '127.0.0.1' || endpoint.username || endpoint.password
        || typeof key !== 'string' || !/^[a-f0-9-]{36}$/.test(key) || directoryReads.has(key) || directoryReads.size >= 64) {
        return proxyToCore(req, res, core, url.search, endpoint, options);
      }
      // Observe the same bounded JSON used for titles without holding up the
      // proxy. On disconnect, malformed, oversized or failed responses, let
      // the ledger use its ordinary independent read within its own deadline.
      const pending: DirectoryRead = { endpoint: endpoint.href };
      const close = (value?: unknown) => {
        if (directoryReads.get(key) !== pending) return;
        directoryReads.delete(key);
        pending.deliver?.(value);
      };
      directoryReads.set(key, pending);
      res.once('close', close);
      try {
        await proxyToCore(req, res, core, url.search, endpoint, { ...options, onDirectory: close });
      } finally {
        close();
      }
      return;
    }
    if (method === 'POST' && /^\/api\/loopx\/(?:goal\/[^/]+\/permission|goals\/[^/]+\/gates\/[^/]+\/resolve)$/.test(path)
      && !authCtx.isPermanentToken && !authCtx.isLinkToken) throw new HttpError(401, 'unauthorized');
    const permission = /^\/api\/loopx\/goals\/([^/]+)\/permission$/.exec(path);
    if (permission && method === 'POST') {
      // As for one-shot escalations, a local transport alone cannot grant a wider sandbox.
      if (!authCtx.isPermanentToken && !authCtx.isLinkToken) throw new HttpError(401, 'unauthorized');
      try {
        if (!deps.loopx) throw new HttpError(409, 'goal_binding_unavailable');
        const id = decodeURIComponent(permission[1]);
        if (!/^[\w][\w.-]{0,159}$/.test(id)) throw new HttpError(400, 'invalid_goal_id');
        const body = await readJson(req, 1024);
        return sendJson(res, 200, await deps.loopx.setGoalPermission(id, body));
      } catch (err) {
        const status = err instanceof HttpError ? err.status : err instanceof URIError ? 400 : 409;
        const code = status === 400 ? 'invalid_goal_permission_request'
          : err instanceof HttpError ? err.message : 'goal_permission_change_failed';
        return sendJson(res, status, { ok: false, code, error: err instanceof HttpError ? err.message : code });
      }
    }
    if (path.startsWith('/api/loopx/') && deps.loopx && await deps.loopx.handle(req, res, path, url, authCtx.isPermanentToken)) return;

    const parts = path.split('/').filter(Boolean); // ['api', ...]
    /** Everything that would break if this instance disappeared from the registry. */
    const agentReferences = (id: string) => {
      const threads = [...manager.listThreads(), ...manager.listThreads({ archived: true })].filter((t) => t.agent === id).length;
      const schedules = scheduler?.list().filter((s) => s.agent === id).length ?? 0;
      const teams = manager.coordination?.definitions.list().filter((team) => team.members.some((m) => m.agent === id)).length ?? 0;
      const orders = manager.autoHandover.settings().orders;
      const handoverOrders = Object.entries(orders).filter(([source, targets]) => source === id || targets.some((t) => t.agent === id)).length;
      return { threads, schedules, teams, handoverOrders };
    };

    if (path === '/api/general-settings') {
      if (method === 'GET') return sendJson(res, 200, manager.generalSettings());
      if (method === 'PUT') {
        const saved = manager.saveGeneralSettings(await readJson(req));
        deps.stewardLedger?.supervision.syncTimer();
        return sendJson(res, 200, saved);
      }
    }
    if (path === '/api/draft-model-preferences') {
      if (method === 'GET') return sendJson(res, 200, await manager.draftModelPreferences());
      if (method === 'PUT') return sendJson(res, 200, await manager.saveDraftModelPreferences(await readJson(req)));
      if (method === 'PATCH') return sendJson(res, 200, await manager.patchDraftModelPreference(await readJson(req)));
    }
    if (path === '/api/dispatch-presets') {
      if (method === 'GET') return sendJson(res, 200, manager.dispatchPresets());
      if (method === 'PUT') return sendJson(res, 200, manager.saveDispatchPresets(await readJson(req)));
      if (method === 'PATCH') return sendJson(res, 200, manager.patchDispatchPresets(await readJson(req)));
    }
    if (path === '/api/personal/plan' && method === 'GET') return sendJson(res, 200, await manager.personal.plan.get(url.searchParams.get('range') ?? 'day'));
    // POST /api/personal/agent: switch her agent in place; a conversation under way is handed over.
    if (path === '/api/personal/agent' && method === 'POST') return sendJson(res, 200, await manager.personal.switchAgent(await readJson(req)));
    if (path === '/api/personal/settings') {
      if (method === 'GET') return sendJson(res, 200, await manager.personal.settingsView());
      if (method === 'PUT') { manager.personal.putSettings(await readJson(req)); return sendJson(res, 200, await manager.personal.settingsView()); }
    }
    if (path === '/api/personal/proactive' && method === 'GET') {
      const proactive = manager.personal.proactive;
      return sendJson(res, 200, url.searchParams.get('summary') === 'true'
        ? { settings: proactive.settings(), counts: proactive.counts(), asking: proactive.asking() }
        : { settings: proactive.settings(), runs: proactive.runs(url.searchParams.get('matterId') ?? undefined) });
    }
    if (path === '/api/personal/proactive/settings' && method === 'PUT') return sendJson(res, 200, await manager.personal.proactive.save(await readJson(req)));
    if (parts[1] === 'personal' && parts[2] === 'proactive' && parts[3] === 'runs' && parts[4] && parts.length === 6) {
      if (parts[5] === 'diff' && method === 'GET') return sendJson(res, 200, await manager.personal.proactive.diff(parts[4]));
      if (['merge', 'discard', 'revert'].includes(parts[5]) && method === 'POST') return sendJson(res, 200, await manager.personal.proactive.act(parts[4], parts[5] as 'merge' | 'discard' | 'revert'));
      if (parts[5] === 'start' && method === 'POST') return sendJson(res, 200, await manager.personal.proactive.startDispatch(parts[4]));
      if (parts[5] === 'answer' && method === 'POST') return sendJson(res, 200, await manager.personal.proactive.answer(parts[4], (await readJson(req))?.answer));
      if (parts[5] === 'close-matter' && method === 'POST') return sendJson(res, 200, manager.personal.proactive.closeMatter(parts[4]));
      if (parts[5] === 'dismiss' && method === 'POST') return sendJson(res, 200, manager.personal.proactive.dismiss(parts[4]));
      if (parts[5] === 'allow-repo' && method === 'POST') return sendJson(res, 200, await manager.personal.proactive.allowRepo(parts[4]));
      // Marking an observation as "this one is fine": a record of the person's judgement, never a start.
      if (parts[5] === 'approve' && method === 'POST') return sendJson(res, 200, manager.personal.proactive.approve(parts[4]));
    }
    if (path === '/api/personal/brief' && method === 'GET') return sendJson(res, 200, manager.briefs.preview(url.searchParams.get('kind')));
    if (path === '/api/personal/brief/last' && method === 'GET') return sendJson(res, 200, manager.briefs.last(url.searchParams.get('kind')));
    if (path === '/api/personal/brief/settings') {
      if (method === 'GET') return sendJson(res, 200, manager.briefs.settings());
      if (method === 'PUT') return sendJson(res, 200, manager.briefs.save(await readJson(req)));
    }
    if (path === '/api/personal/channels/lark') {
      if (method === 'GET') return sendJson(res, 200, manager.lark.settings());
      if (method === 'PUT') return sendJson(res, 200, manager.lark.save(await readJson(req)));
    }
    if (path === '/api/personal/channels/lark/status' && method === 'GET') return sendJson(res, 200, await manager.lark.status());
    // What has reached a matter: the archive the channel keeps of every signal and where it went.
    if (path === '/api/personal/signals' && method === 'GET') {
      const matterId = url.searchParams.get('matterId') ?? undefined;
      const outcome = url.searchParams.get('outcome');
      if (outcome !== null && outcome !== 'unconfirmed') throw new HttpError(400, 'unsupported signal outcome filter');
      const review = outcome === 'unconfirmed';
      if (url.searchParams.get('view') === 'count') {
        if (!review || matterId) throw new HttpError(400, 'the review count is global');
        return sendJson(res, 200, { count: manager.personal.store.unconfirmedSignalCount() });
      }
      const at = url.searchParams.get('afterAt'), key = url.searchParams.get('afterKey');
      if ((at !== null || key !== null) && (!review || !at || at.length > 64 || !Number.isFinite(Date.parse(at)) || !key || key.length > 240)) {
        throw new HttpError(400, 'invalid signal review cursor');
      }
      const cursor = url.searchParams.get('cursor');
      if (cursor !== null && (!matterId || review)) throw new HttpError(400, 'a signal cursor requires its matter');
      const scope = manager.lark.materialScope();
      let page: { signals: SignalRecord[]; nextCursor?: { at: string; key: string } | string | null };
      if (review) {
        const rows = manager.personal.store.listSignals({ matterId, unconfirmed: true,
          after: at && key ? { at, key } : undefined, limit: 51, materialScope: scope });
        const last = rows[49];
        page = { signals: rows.slice(0, 50), nextCursor: rows.length > 50 ? { at: last.at, key: last.key } : null };
      } else {
        page = matterId ? manager.personal.store.matterSignalPage(matterId, scope, cursor)
          : { signals: manager.personal.store.listSignals({ limit: 50, materialScope: scope }) };
      }
      return sendJson(res, 200, { ...page, signals: page.signals.map(({ payload, disposition, ...rest }) => {
        const signal = payload as { summary?: unknown; source?: unknown; meeting?: unknown };
        return { ...rest, ...(needsRouterReview(disposition) ? {
          review: { owner: 'me', route: 'personal-router', since: rest.at, ageMs: Math.max(0, Date.now() - Date.parse(rest.at)) },
        } : {}), summary: signal.summary ?? null, source: signal.source ?? null, ...(signal.meeting ? { meeting: signal.meeting } : {}), disposition };
      }) });
    }
    if (parts[1] === 'personal' && parts[2] === 'signals' && parts[3] && parts[4] === 'reconcile' && parts.length === 5 && method === 'POST') {
      let key: string;
      try { key = decodeURIComponent(parts[3]); } catch { throw new HttpError(400, 'invalid signal key'); }
      const record = manager.lark.reconcileSignal(key);
      return sendJson(res, 200, { key: record.key, disposition: record.disposition, routerNeedsReview: needsRouterReview(record.disposition) });
    }
    if (parts[1] === 'personal' && parts[2] === 'signals' && parts[3] && parts[4] === 'material' && parts.length === 5 && method === 'GET') {
      let key: string;
      try { key = decodeURIComponent(parts[3]); } catch { throw new HttpError(400, 'invalid signal key'); }
      const read = await manager.lark.readMaterial(key);
      return sendJson(res, 200, { key, ...read });
    }
    if (path === '/api/personal/channels/lark/run' && method === 'POST') return sendJson(res, 200, await manager.lark.run());
    if (path === '/api/personal/channels/lark/search' && method === 'GET') return sendJson(res, 200, await manager.lark.search(url.searchParams.get('kind'), url.searchParams.get('q')));
    if (path === '/api/personal/say' && method === 'POST') return sendJson(res, 201, await manager.personal.router.say(await readJson(req)));
    if (path === '/api/personal/router' && method === 'GET') return sendJson(res, 200, manager.personal.router.status());
    if (path === '/api/personal/profile') {
      if (method === 'GET') return sendJson(res, 200, manager.personal.profile());
      if (method === 'PUT') return sendJson(res, 200, await manager.personal.saveProfile(await readJson(req)));
    }
    if (path === '/api/personal/paths' && method === 'POST') {
      const body = await readJson(req);
      const rawPaths = body && typeof body === 'object' && !Array.isArray(body)
        ? (body as { paths?: unknown }).paths
        : undefined;
      return sendJson(res, 200, manager.personal.personalPaths(rawPaths));
    }
    if (path === '/api/personal/text' && method === 'GET') {
      return sendJson(res, 200, manager.personal.readPersonalText(url.searchParams.get('path')));
    }
    if (path === '/api/personal/files' && method === 'GET') {
      const file = manager.personal.getPersonalImage(url.searchParams.get('path'));
      res.writeHead(200, {
        'Content-Type': file.mimeType,
        'Content-Length': file.size,
        'Cache-Control': 'private, max-age=30',
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy': "sandbox; default-src 'none'; style-src 'unsafe-inline'",
      });
      createReadStream(file.path).pipe(res);
      return;
    }
    // The onboarding explore: readonly sources, one model judgement, a validated recommendation.
    if (path === '/api/personal/explore/sources' && method === 'GET') return sendJson(res, 200, await manager.personal.explore.sources());
    if (path === '/api/personal/explore') {
      if (method === 'GET') return sendJson(res, 200, manager.personal.explore.status());
      if (method === 'POST') {
        const started = manager.personal.explore.start(await readJson(req));
        return sendJson(res, started.running ? 200 : 202, { id: started.id });
      }
      if (method === 'DELETE') return sendJson(res, 200, manager.personal.explore.cancel());
    }
    if (path === '/api/wishes' && method === 'GET') return sendJson(res, 200, url.searchParams.get('summary') === 'true' ? { count: manager.personal.store.wishCount() } : manager.personal.store.listWishes());
    if (path === '/api/todos/summary') {
      if (method === 'GET') return sendJson(res, 200, manager.personal.summary.status());
      if (method === 'POST') return sendJson(res, 201, await manager.personal.summary.start(await readJson(req)));
    }
    if (parts[1] === 'todos' && parts[2] && parts[3] === 'delegate' && method === 'POST') return sendJson(res, 201, await manager.personal.delegate(parts[2], await readJson(req)));
    if (parts[1] === 'todos' && parts[2] && parts[3] === 'note') {
      if (method === 'GET') return sendJson(res, 200, manager.personal.note(parts[2]));
      if (method === 'PUT') return sendJson(res, 200, manager.personal.writeNote(parts[2], await readJson(req)));
    }
    if (parts[1] === 'todos' && parts[2] && parts[3] === 'proposals' && parts[4] && ['accept', 'dismiss'].includes(parts[5]) && method === 'POST') {
      return sendJson(res, 200, manager.personal.resolveProposal(parts[2], parts[4], parts[5] as 'accept' | 'dismiss', (await readJson(req)).rev));
    }

    if (path.startsWith('/api/push/')) {
      if (!deps.push) throw new HttpError(503, 'push is unavailable');
      if (path === '/api/push/settings' && method === 'GET') return sendJson(res, 200, await deps.push.getSettings());
      if (path === '/api/push/settings' && method === 'PUT') return sendJson(res, 200, deps.push.putSettings(await readJson(req)));
      if (path === '/api/push/status' && method === 'GET') return sendJson(res, 200, await deps.push.status(url.searchParams.get('summary') === 'true'));
      if (path === '/api/push/held' && method === 'GET') return sendJson(res, 200, deps.push.listHeld());
      if (path === '/api/push/held' && method === 'DELETE') return sendJson(res, 200, deps.push.clearHeld());
      if (path === '/api/push/test' && method === 'POST') return sendJson(res, 202, deps.push.test());
    }

    if (path.startsWith('/api/feishu/')) {
      if (!deps.feishu) throw new HttpError(503, 'Feishu is unavailable');
      if (path === '/api/feishu/settings' && method === 'GET') return sendJson(res, 200, deps.feishu.getSettings());
      if (path === '/api/feishu/settings' && method === 'PUT') return sendJson(res, 200, deps.feishu.putSettings(await readJson(req)));
      if (path === '/api/feishu/status' && method === 'GET') return sendJson(res, 200, await deps.feishu.status(url.searchParams.get('summary') === 'true'));
      if (path === '/api/feishu/setup' && method === 'POST') return sendJson(res, 200, await deps.feishu.startSetup());
      if (path === '/api/feishu/login' && method === 'POST') return sendJson(res, 200, await deps.feishu.startLogin());
      if (path === '/api/feishu/setup' && method === 'DELETE') return sendJson(res, 200, await deps.feishu.cancelSetup());
      if (path === '/api/feishu/test' && method === 'POST') return sendJson(res, 202, await deps.feishu.test());
    }

    if (path === '/api/tools/command' && method === 'POST') {
      if (!manager.borrowing) throw new HttpError(503, 'tool borrowing is unavailable');
      return sendJson(res, 200, await manager.borrowing.command('operator', await readJson(req)));
    }
    if (parts[1] === 'tool-artifacts' && parts.length === 4 && method === 'GET') {
      if (!manager.borrowing) throw new HttpError(503, 'tool borrowing is unavailable');
      return sendToolArtifact(manager.borrowing, 'operator', parts[2], parts[3], res);
    }

    // Other machines. One level only: a machine reached through its socket does not pass requests on.
    if (parts[1] === 'hosts' && hosts && !trusted) {
      // GET /api/hosts, POST /api/hosts { label }
      if (path === '/api/hosts') {
        if (method === 'GET') return sendJson(res, 200, hosts.list());
        if (method === 'POST') return sendJson(res, 201, await hosts.add(await readJson(req)));
      }
      // GET /api/hosts/ssh/aliases: explicit aliases from local ~/.ssh/config
      if (path === '/api/hosts/ssh/aliases' && method === 'GET') {
        return sendJson(res, 200, { aliases: hosts.sshAliases() });
      }
      // POST /api/hosts/ssh/probe { alias }: read-only remote prerequisite check
      if (path === '/api/hosts/ssh/probe' && method === 'POST') {
        const body = await readJson(req);
        return sendJson(res, 200, await hosts.probeSsh(body?.alias));
      }
      // POST /api/hosts/ssh { alias, label? }: connect an SSH host via supervised reverse-tunnel relay
      if (path === '/api/hosts/ssh' && method === 'POST') {
        return sendJson(res, 201, await hosts.addSsh(await readJson(req)));
      }
      // Operator-only execution for maintenance scripts; node tokens cannot access this route.
      if (method === 'POST' && parts[2] && parts[3] === 'exec' && !parts[4]) {
        const body = await readJson(req);
        if (!body || typeof body.command !== 'string' || !body.command.trim()) throw new HttpError(400, 'command is required');
        if (body.input !== undefined && typeof body.input !== 'string') throw new HttpError(400, 'input must be a string');
        const result = await hosts.exec(parts[2], body.command, { input: body.input });
        return sendJson(res, 200, { stdout: result.stdout.toString('base64'), stderr: result.stderr, code: result.code });
      }
      // DELETE /api/hosts/:id
      if (method === 'DELETE' && parts[2] && !parts[3]) {
        hosts.remove(parts[2]);
        res.writeHead(204).end();
        return;
      }
      // POST /api/hosts/:id/reconnect: refresh the node connection state
      if (method === 'POST' && parts[2] && parts[3] === 'reconnect' && !parts[4]) {
        return sendJson(res, 200, await hosts.reconnect(parts[2]));
      }
      // /api/hosts/:id/proxy/...: the same API, answered by that machine's daemon
      if (parts[2] && parts[3] === 'proxy' && parts[4]) {
        if (parts[4] === 'hosts') throw new HttpError(400, 'a machine does not pass requests on to others');
        const rest = path.slice(`/api/hosts/${parts[2]}/proxy/`.length);
        const target = `/api/${rest}`;
        const targetCorePath = corePath(target);
        if (ownerSessionRestriction(targetCorePath) || isStewardUploads(targetCorePath) || attachedHandoff(target)?.[2]) throw new HttpError(403, 'Local owner access required');
        return hosts.proxy(decodeURIComponent(parts[2]), target + url.search, req, res);
      }
    }

    if (parts[1] === 'voice') {
      if (!voice) throw new HttpError(501, 'voice_unavailable');
      if (method === 'GET' && parts[2] === 'providers' && !parts[3]) {
        return sendJson(res, 200, { providers: await voice.refresh() });
      }
      // Separate browser ownership from the shared Hub bearer. Never accept it from a URL or body.
      // Pages loaded before the rename to LoopX still send the old header.
      const ownerId = req.headers['x-loopx-voice-owner'] ?? req.headers['x-loochat-voice-owner'] ?? req.headers['x-rah-voice-owner'];
      if (typeof ownerId !== 'string' || !/^[a-zA-Z0-9_-]{20,128}$/.test(ownerId)) {
        throw new HttpError(400, 'voice_owner_required');
      }
      if (method === 'POST' && !parts[2]) return sendJson(res, 201, await voice.open(ownerId, await readJson(req, 128 * 1024)));
      const access = { id: parts[2] ?? '', extensionId: 'voice', ownerId };
      if (method === 'DELETE' && parts[2] && !parts[3]) {
        await voice.sessions.stop(access);
        res.writeHead(204).end();
        return;
      }
      if (method === 'POST' && parts[2] && !parts[4]) {
        if (parts[3] === 'text') {
          const body = await readJson(req);
          await voice.sessions.appendText(access, body?.text, { images: body?.images, videos: body?.videos });
          return sendJson(res, 200, {});
        }
        if (parts[3] === 'heartbeat') return sendJson(res, 200, voice.sessions.heartbeat(access));
        if (parts[3] === 'connected') return sendJson(res, 200, voice.sessions.mediaConnected(access));
      }
      if (method === 'GET' && parts[2] && parts[3] === 'events' && !parts[4]) {
        voice.sessions.get(access); // Reject another browser before opening any response stream.
        openSse(res, true);
        let off = () => {};
        let closed = false;
        const close = () => {
          if (closed) return;
          closed = true;
          off();
          void voice.sessions.stop(access);
        };
        res.once('close', close);
        off = voice.sessions.subscribe(access, event => {
          if (closed) return;
          // A stalled browser cannot accumulate unbounded transcript or SDP buffers.
          if (res.writableLength > 128 * 1024) { close(); res.destroy(); return; }
          res.write(`data: ${JSON.stringify(event)}\n\n`);
          if (event.type === 'state' && (event.session.state === 'closed' || event.session.state === 'failed')) res.end();
        });
        if (closed) off();
        return;
      }
      throw new HttpError(404, 'voice_route_not_found');
    }

    // `tz` is the viewer's IANA zone, so a day starts at their midnight rather than the host's.
    if (method === 'GET' && path === '/api/usage/daily') {
      const tz = url.searchParams.get('tz') || undefined;
      try { if (tz) new Intl.DateTimeFormat('en-CA', { timeZone: tz }); } catch { throw new HttpError(400, '时区无效'); }
      return sendJson(res, 200, manager.usageDaily(url.searchParams.get('agent') ?? '', tz));
    }
    if (method === 'GET' && (path === '/api/usage' || path === '/api/usage/costs')) {
      const hours = Number(url.searchParams.get('hours') ?? 24);
      if (![1, 24, 168].includes(hours)) throw new HttpError(400, '统计范围须为 1、24 或 168 小时');
      const agent = url.searchParams.get('agent') ?? '';
      return sendJson(res, 200, path === '/api/usage/costs' ? manager.usageCosts(hours, agent) : manager.usageReport(hours, agent));
    }
    // The daily digest of what was asked and what was called. `days` clamps to 1..90.
    if (method === 'GET' && path === '/api/activity') {
      const days = Number(url.searchParams.get('days') ?? 14);
      if (!Number.isFinite(days)) throw new HttpError(400, '天数须为数字');
      return sendJson(res, 200, { days: manager.activityReport(days, url.searchParams.get('agent') ?? '') });
    }
    if (method === 'GET' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && parts[3] === 'diagnostics' && !parts[4]) {
      return sendJson(res, 200, await manager.agentDiagnostic(parts[2], url.searchParams.get('refresh') === '1'));
    }

    // POST /api/agents: add an instance (another CLI, another account)
    if (method === 'POST' && path === '/api/agents/accounts') {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      return sendJson(res, 201, await registry.createAccount(await readJson(req)));
    }

    if (parts[0] === 'api' && parts[1] === 'agents' && parts[2] && parts[3] === 'login' && !parts[5]) {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      res.setHeader('Cache-Control', 'no-store');
      if (method === 'POST' && !parts[4]) return sendJson(res, 201, registry.startLogin(parts[2]));
      if (parts[4]) {
        const login = registry.login(parts[2], parts[4]);
        if (method === 'GET') return sendJson(res, 200, { id: parts[4], ...login.state() });
        if (method === 'POST') {
          const body = await readJson(req);
          if (typeof body?.code !== 'string') throw new HttpError(400, 'a code is required');
          login.submit(body.code.trim());
          return sendJson(res, 200, { id: parts[4], ...login.state() });
        }
        if (method === 'DELETE') {
          login.cancel();
          res.writeHead(204).end();
          return;
        }
      }
    }

    if (method === 'POST' && path === '/api/agents') {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      const body = await readJson(req);
      return sendJson(res, 201, await registry.add(body));
    }

    // PATCH /api/agents/:id: change hub-owned settings without changing the instance id.
    if (method === 'PATCH' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && !parts[3]) {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      const body = await readJson(req);
      const instance = await registry.update(parts[2], { label: body.label, hidden: body.hidden, streamBridge: body.streamBridge });
      if (body.streamBridge !== undefined) manager.agentSettingsChanged(parts[2]);
      return sendJson(res, 200, instance);
    }

    // DELETE /api/agents/:id: remove only the hub's registration. Native files stay untouched.
    if (method === 'DELETE' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && !parts[3]) {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      registry.get(parts[2]);
      const references = agentReferences(parts[2]);
      if (Object.values(references).some((n) => n > 0)) {
        throw new HttpError(409, 'agent is still in use', { references });
      }
      await registry.remove(parts[2]);
      res.writeHead(204).end();
      return;
    }

    // GET /api/agents/:id/references: what would block removing this instance
    if (method === 'GET' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && parts[3] === 'references' && !parts[4]) {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      registry.get(parts[2]);
      return sendJson(res, 200, agentReferences(parts[2]));
    }

    // POST /api/agents/:id/login-terminal: start the CLI's login in a web terminal, in this
    // instance's own account environment. The command is built on the daemon, never sent by a page.
    if (method === 'POST' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && parts[3] === 'login-terminal' && !parts[4]) {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      if (!terminals) throw new HttpError(501, 'terminals are not enabled');
      const adapter = registry.adapters.get(parts[2]);
      if (!adapter) throw new HttpError(404, `unknown agent: ${parts[2]}`);
      const command = adapter.loginCommand?.();
      if (!command) throw new HttpError(400, 'this agent cannot be signed in from the hub');
      const cwd = manager.allowedWorkdirs[0] ?? process.cwd();
      const terminal = terminals.create(cwd);
      terminals.input(terminal.id, `${command}\r`);
      return sendJson(res, 201, { terminalId: terminal.id });
    }

    // GET /api/agents/:id/sessions: conversations the agent already has, for importing
    if (method === 'GET' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && parts[3] === 'sessions') {
      return sendJson(res, 200, await manager.listAgentSessions(parts[2]));
    }

    // GET /api/search?q=: turns in which the words were said, across every thread.
    if (method === 'GET' && parts[0] === 'api' && parts[1] === 'search' && !parts[2]) {
      return sendJson(res, 200, manager.search(url.searchParams.get('q')));
    }

    if (parts.join('/') === 'api/handover-settings') {
      if (method === 'GET') return sendJson(res, 200, manager.autoHandover.settings());
      if (method === 'PUT') return sendJson(res, 200, manager.autoHandover.configure(await readJson(req)));
    }

    // GET /api/agents/:id/quota: plan usage, read outside any session and cached briefly.
    // ?refresh=1 skips the cache: the dashboard's refresh button means "ask again now".
    if (method === 'GET' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && parts[3] === 'quota') {
      return sendJson(res, 200, await manager.agentQuota(parts[2], url.searchParams.get('refresh') === '1'));
    }

    // GET /api/agents/:id/stream-bridge: would the experimental bridge work on this install
    // right now? Advisory status for the settings sheet; turns degrade on their own anyway.
    if (method === 'GET' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && parts[3] === 'stream-bridge' && !parts[4]) {
      if (!registry) throw new HttpError(404, 'this daemon has no agent registry');
      const adapter = registry.adapters.get(parts[2]);
      if (!adapter) throw new HttpError(404, `unknown agent: ${parts[2]}`);
      if (!adapter.capabilities.streamBridge || !adapter.streamBridgeEnvironment) throw new HttpError(400, 'this agent has no experimental stream bridge');
      const { incompatible } = await adapter.streamBridgeEnvironment(true);
      return sendJson(res, 200, incompatible === undefined ? { compatible: true } : { compatible: false, reason: incompatible });
    }

    // GET /api/agents/:id/commands
    if (method === 'GET' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && parts[3] === 'commands') {
      return sendJson(res, 200, await manager.listCommands(parts[2], url.searchParams.get('cwd') ?? undefined));
    }

    // GET /api/agents/:id/models
    if (method === 'GET' && parts[0] === 'api' && parts[1] === 'agents' && parts[2] && parts[3] === 'models') {
      return sendJson(res, 200, await manager.listModels(parts[2], url.searchParams.get('refresh') === '1'));
    }

    const optionalInventoryCwd = (): string | undefined => {
      const raw = url.searchParams.get('cwd');
      if (!raw) return undefined;
      const dir = resolve(raw);
      if (!isWithinWorkdirs(dir, manager.dirs.all())) throw new HttpError(400, 'cwd is not in the allowed workdirs');
      return dir;
    };

    // Skills: what each agent instance has, where it came from, and how a copy moves between
    // agents and machines. The page drives cross-machine sync itself, through these same routes.
    if (parts[1] === 'skills' && !parts[2]) {
      if (method === 'GET') return sendJson(res, 200, await manager.skills.listing(optionalInventoryCwd()));
      if (method === 'DELETE') {
        manager.skills.remove(url.searchParams.get('name') ?? '', url.searchParams.get('path'));
        res.writeHead(204).end();
        return;
      }
    }
    // GET /api/skills/detail?name=&path=: one skill and its SKILL.md, for the page to read
    if (method === 'GET' && parts[1] === 'skills' && parts[2] === 'detail' && !parts[3]) {
      return sendJson(res, 200, await manager.skills.detail(url.searchParams.get('name') ?? '', url.searchParams.get('path'), optionalInventoryCwd()));
    }
    // GET /api/skills/export?name=&path=: a skill packed to carry to another machine
    if (method === 'GET' && parts[1] === 'skills' && parts[2] === 'export' && !parts[3]) {
      return sendJson(res, 200, manager.skills.payload(url.searchParams.get('name') ?? '', url.searchParams.get('path')));
    }
    // POST /api/skills/install { from?: { name, path }, skill?: payload, targets: [agent], overwrite? }
    if (method === 'POST' && parts[1] === 'skills' && parts[2] === 'install' && !parts[3]) {
      return sendJson(res, 200, await manager.skills.install(await readJson(req, 24 * 1024 * 1024)));
    }

    // MCP: what each agent instance's own config says, plus the one-entry writes the page asks
    // for. Cross-machine installs are driven by the page, machine by machine, like skill sync.
    // GET /api/mcp: this machine's scan
    if (method === 'GET' && parts[1] === 'mcp' && !parts[2]) return sendJson(res, 200, await manager.mcp.listing(optionalInventoryCwd()));
    // DELETE /api/mcp?agent=&name=: take one server out of one instance's config
    if (method === 'DELETE' && parts[1] === 'mcp' && !parts[2]) {
      await manager.mcp.remove(url.searchParams.get('agent') ?? '', url.searchParams.get('name') ?? '');
      res.writeHead(204).end();
      return;
    }
    // POST /api/mcp/install { targets: [agent], name, config, overwrite? }
    if (method === 'POST' && parts[1] === 'mcp' && parts[2] === 'install' && !parts[3]) {
      return sendJson(res, 200, await manager.mcp.install(await readJson(req, 128 * 1024)));
    }
    // Registry entries: the business line and purpose in words, plus manually registered servers.
    // They belong to the hub the page talks to; the scan above stays per machine.
    if (parts[1] === 'mcp' && parts[2] === 'entries' && !parts[3]) {
      if (method === 'GET') return sendJson(res, 200, manager.mcp.entries.list());
      if (method === 'PUT') return sendJson(res, 200, manager.mcp.entries.save(await readJson(req, 128 * 1024)));
    }
    // DELETE /api/mcp/entries/:name
    if (method === 'DELETE' && parts[1] === 'mcp' && parts[2] === 'entries' && parts[3] && !parts[4]) {
      if (!manager.mcp.entries.remove(parts[3])) throw new HttpError(404, `没有名为 ${parts[3]} 的登记条目`);
      res.writeHead(204).end();
      return;
    }

    if (parts[1] === 'work-sources' && method === 'GET') {
      const consumer = url.searchParams.get('consumer') || undefined;
      if (consumer && !extensions?.list().some(s => s.manifest.id === consumer && s.enabled && s.granted.includes('worksource.read'))) throw new HttpError(403, 'work_source_permission_required');
      const result = await extensions?.external?.projections(consumer, url.searchParams.get('threadId') || undefined, url.searchParams.get('refresh') === '1') ?? [];
      if (consumer && !extensions?.list().some(s => s.manifest.id === consumer && s.enabled && s.granted.includes('worksource.read'))) throw new HttpError(403, 'work_source_permission_required');
      return sendJson(res, 200, result);
    }
    // LoopX extensions: the built-in catalog and what is installed on this machine.
    if (parts[1] === 'extensions') {
      if (!extensions) throw new HttpError(501, '此 daemon 未启用扩展');
      if (method === 'GET' && !parts[2]) await voice?.refresh();
      const external = extensions.external;
      if (parts[2] === 'prepare' && method === 'POST') {
        if (!external) throw new HttpError(501, 'external_extensions_unavailable');
        const body = await readJson(req);
        return sendJson(res, 200, await external.prepare(body?.origin, body?.sha256));
      }
      if (parts[2] === 'commit' && method === 'POST') {
        if (!external) throw new HttpError(501, 'external_extensions_unavailable');
        const body = await readJson(req);
        return sendJson(res, 200, await external.install(body?.token, body?.granted));
      }
      if (external?.has(parts[2])) {
        if (parts[3] === 'configuration') {
          if (method === 'GET') return sendJson(res, 200, external.configuration(parts[2]));
          if (method === 'PUT') return sendJson(res, 200, await external.configure(parts[2], await readJson(req)));
        }
        if (parts[3] === 'detect' && method === 'POST') return sendJson(res, 200, await external.detect(parts[2]));
        if (parts[3] === 'rollback' && method === 'POST') return sendJson(res, 200, external.rollback(parts[2]));
      }
      // GET /api/extensions
      if (method === 'GET' && !parts[2]) return sendJson(res, 200, extensions.list());
      // 自动取名: its settings, and a dry run of its rules on one thread.
      if (autotitle && parts[2] === 'autotitle' && parts[3] === 'settings' && !parts[4]) {
        if (method === 'GET') { extensions.demand('autotitle', 'events.summary'); return sendJson(res, 200, { settings: autotitle.settings(), status: autotitle.status(), pass: autotitle.passState(), defaultRules: DEFAULT_RULES }); }
        if (method === 'PUT') { extensions.demand('autotitle', 'events.summary'); return sendJson(res, 200, autotitle.configure(await readJson(req))); }
      }
      if (autotitle && method === 'POST' && parts[2] === 'autotitle' && parts[3] === 'preview' && !parts[4]) {
        const body = await readJson(req);
        if (typeof body?.threadId !== 'string') throw new HttpError(400, 'threadId missing');
        return sendJson(res, 200, await autotitle.name(body.threadId, { apply: false }));
      }
      // POST /api/extensions/autotitle/organize: name the backlog of default-titled threads.
      if (autotitle && method === 'POST' && parts[2] === 'autotitle' && parts[3] === 'organize' && !parts[4]) {
        extensions.demand('autotitle', 'events.summary');
        return sendJson(res, 200, autotitle.organize());
      }
      // Only the installed extension with a current grant may inspect native memory.
      if (method === 'GET' && parts[2] && parts[3] === 'memory') {
        if (parts[4] === 'sources' && !parts[5]) return sendJson(res, 200, await extensions.memorySources(parts[2]));
        if (parts[4] && parts[5] === 'files' && !parts[6]) return sendJson(res, 200, await extensions.memoryList(parts[2], parts[4]));
        if (parts[4] && parts[5] === 'document' && !parts[6]) return sendJson(res, 200, await extensions.memoryRead(parts[2], parts[4], url.searchParams.get('id') ?? ''));
      }
      // POST /api/extensions/:id/install { granted }: exactly the permissions the manifest asks for
      if (method === 'POST' && parts[2] && parts[3] === 'install' && !parts[4]) {
        if (extensions.list().find(e => e.manifest.id === parts[2])?.manifest.requires?.agentCapabilities?.includes('realtimeVoice')) await voice?.refresh(true);
        return sendJson(res, 200, extensions.install(parts[2], (await readJson(req))?.granted));
      }
      // PATCH /api/extensions/:id { enabled }
      if (method === 'PATCH' && parts[2] && !parts[3]) {
        const body = await readJson(req);
        // Disabling must revoke immediately, even while a provider probe is stalled.
        if (body?.enabled === true && extensions.list().find(e => e.manifest.id === parts[2])?.manifest.requires?.agentCapabilities?.includes('realtimeVoice')) await voice?.refresh(true);
        return sendJson(res, 200, extensions.setEnabled(parts[2], body?.enabled));
      }
      // DELETE /api/extensions/:id
      if (method === 'DELETE' && parts[2] && !parts[3]) {
        extensions.uninstall(parts[2]);
        res.writeHead(204).end();
        return;
      }
    }

    // GET /api/config: the project roots, and whether threads can work outside a project
    if (method === 'GET' && path === '/api/config') return sendJson(res, 200, manager.workdirsConfig());

    // An authenticated caller can copy a portable pointer without creating a grant or reading history.
    if (method === 'GET' && path === '/api/context-references/machine') return sendJson(res, 200, { machineId: manager.references.machineId });

    // Browse candidate project folders without widening file access or allowed working directories.
    if (method === 'POST' && path === '/api/context-references') {
      return sendJson(res, 201, manager.references.create((await readJson(req)) ?? {}));
    }

    if (method === 'GET' && path === '/api/project-directories') {
      return sendJson(res, 200, listProjectDirectories(manager.allowedWorkdirs, url.searchParams.get('path') ?? undefined));
    }

    // POST /api/workdirs { path }, DELETE /api/workdirs?path=: project roots added from the page
    if (path === '/api/workdirs') {
      if (method === 'POST') return sendJson(res, 200, manager.addWorkdir((await readJson(req))?.path));
      if (method === 'DELETE') return sendJson(res, 200, manager.removeWorkdir(url.searchParams.get('path')));
    }

    // POST /api/projects { parent, name, git }: a new project folder
    if (method === 'POST' && path === '/api/projects') return sendJson(res, 201, await manager.createProject((await readJson(req)) ?? {}));

    // GET /api/directories?path=...
    if (method === 'GET' && path.startsWith('/api/directories')) {
      const dirPath = url.searchParams.get('path') ?? '';
      return sendJson(res, 200, listDirectory(manager.allowedWorkdirs, dirPath));
    }

    // GET /api/directory-tree?root=...
    if (method === 'GET' && path.startsWith('/api/directory-tree')) {
      const root = url.searchParams.get('root') ?? '';
      const maxDepth = Number(url.searchParams.get('maxDepth') ?? 3) || 3;
      return sendJson(res, 200, buildDirectoryTree(manager.allowedWorkdirs, root, maxDepth));
    }

    // GET /api/local-sessions?limit=&cursor=: this machine's agent conversations that are not
    // threads here, newest first, one page at a time. A visible page keeps the background scan
    // fresh; the rows leave the list the moment one becomes a thread (POST /api/threads/import).
    if (method === 'GET' && path === '/api/local-sessions') {
      if (!localSessions) throw new HttpError(404, 'this daemon does not list local sessions');
      localSessions.ensureFresh();
      return sendJson(res, 200, localSessions.page(url.searchParams.get('limit'), url.searchParams.get('cursor')));
    }

    if (method === 'GET' && path === '/api/steward/ledger') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward ledger unavailable');
      const limit = url.searchParams.has('limit') ? Number(url.searchParams.get('limit')) : undefined;
      const core = deps.coreUrl ?? deps.loopx?.coreEndpoint;
      const key = url.searchParams.get('directoryRead');
      const pending = key && authCtx.isPermanentToken ? directoryReads.get(key) : undefined;
      let directory: Promise<unknown> | undefined;
      if (pending && pending.endpoint === core?.href && !pending.deliver) {
        // List updates can cancel the ledger while its directory is still loading.
        // Keep one reader at a time and never start a fallback for a lost client.
        directory = new Promise((resolve, reject) => {
          pending.deliver = resolve;
          res.once('close', () => {
            if (res.writableFinished || pending.deliver !== resolve) return;
            delete pending.deliver;
            reject(new Error('Ledger client disconnected'));
          });
        });
      }
      return sendJson(res, 200, await deps.stewardLedger.readLedger({
        directory,
        cursor: url.searchParams.get('cursor'),
        limit,
        includeDoneSince: url.searchParams.get('includeDoneSince'),
        ...(core !== undefined ? { coreUrl: core } : {}),
      }));
    }

    if (method === 'GET' && path === '/api/steward/sessions/find') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward session lookup unavailable');
      const limit = url.searchParams.has('limit') ? Number(url.searchParams.get('limit')) : undefined;
      return sendJson(res, 200, await deps.stewardLedger.sessionsFind({
        query: url.searchParams.get('q') ?? '',
        repo: url.searchParams.get('repo'),
        agent: url.searchParams.get('agent'),
        cursor: url.searchParams.get('cursor'),
        limit,
      }));
    }

    if (method === 'GET' && path === '/api/steward/sessions/read') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward session read unavailable');
      const kind = url.searchParams.get('kind');
      if (kind !== 'workbench_thread' && kind !== 'local_session') throw new HttpError(400, 'invalid_target_kind');
      const id = url.searchParams.get('id') ?? '';
      if (!id) throw new HttpError(400, 'missing_target_id');
      const maxChars = url.searchParams.has('maxChars') ? Number(url.searchParams.get('maxChars')) : undefined;
      const rawMode = url.searchParams.get('mode');
      return sendJson(res, 200, await deps.stewardLedger.sessionRead({
        kind,
        id,
        agent: url.searchParams.get('agent'),
        mode: rawMode === 'outline' || rawMode === 'recent_turns' || rawMode === 'turn_range' ? rawMode : null,
        cursor: url.searchParams.get('cursor') ?? url.searchParams.get('turnCursor'),
        maxChars,
      }));
    }

    if (method === 'GET' && path === '/api/steward/escalations') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward escalations unavailable');
      return sendJson(res, 200, { proposals: deps.stewardLedger.escalations.list({
        status: url.searchParams.get('status'),
        goalId: url.searchParams.get('goalId'),
        parentThreadId: url.searchParams.get('parentThreadId'),
      }) });
    }

    const escalationDecisionMatch = /^\/api\/steward\/escalations\/([^/]+)\/decide$/.exec(path);
    if (method === 'POST' && escalationDecisionMatch) {
      // Trusted local transport is not owner approval; require a valid owner login on this route.
      if (!authCtx.isPermanentToken && !authCtx.isLinkToken) throw new HttpError(401, 'unauthorized');
      if (!deps.stewardLedger) throw new HttpError(404, 'steward escalations unavailable');
      const body = await readJson(req);
      if (body.decision !== 'approve' && body.decision !== 'reject') {
        throw new HttpError(400, 'invalid_escalation_decision');
      }
      if (body.note !== undefined && typeof body.note !== 'string') throw new HttpError(400, 'invalid_escalation_note');
      return sendJson(res, 200, await deps.stewardLedger.escalations.decide(
        decodeURIComponent(escalationDecisionMatch[1]!), body.decision, body.note,
      ));
    }

    if (method === 'GET' && path === '/api/steward/tasks') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward tasks unavailable');
      const limit = url.searchParams.has('limit') ? Number(url.searchParams.get('limit')) : undefined;
      const status = url.searchParams.get('status') as NonNullable<Parameters<typeof deps.stewardLedger.dispatch.listTasks>[0]>['status'];
      return sendJson(res, 200, {
        tasks: deps.stewardLedger.dispatch.listTasks({
          status: status || null,
          planId: url.searchParams.get('planId'),
          goalId: url.searchParams.get('goalId'),
          parentThreadId: url.searchParams.get('parentThreadId'),
          limit,
        }),
      });
    }

    if (method === 'POST' && path === '/api/steward/tasks/plan') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward dispatch unavailable');
      const body = await readJson(req);
      return sendJson(res, 200, await deps.stewardLedger.dispatch.taskPlan({
        tasks: Array.isArray(body.tasks) ? body.tasks : [],
        requireApproval: body.requireApproval === true,
        returnRoute: body.returnRoute ?? null,
      }));
    }

    const approvalDetail = /^\/api\/steward\/plans\/([^/]+)$/.exec(path);
    if (method === 'GET' && approvalDetail) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward dispatch unavailable');
      return sendJson(res, 200, deps.stewardLedger.inbox.readApprovalPlan(decodeURIComponent(approvalDetail[1]!), {
        goalId: url.searchParams.get('goalId'), parentThreadId: url.searchParams.get('parentThreadId'),
      }));
    }

    const stewardPlanMatch = /^\/api\/steward\/plans\/([^/]+)\/(approve|reject)$/.exec(path);
    if (method === 'POST' && stewardPlanMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward dispatch unavailable');
      const planId = decodeURIComponent(stewardPlanMatch[1]!);
      const body = await readJson(req);
      if (!body || typeof body !== 'object' || Array.isArray(body)) throw new HttpError(400, 'invalid_plan_decision');
      const detailVersion = body.detailVersion;
      if (detailVersion !== undefined && (typeof detailVersion !== 'string' || !detailVersion.trim())) {
        throw new HttpError(400, 'invalid_detail_version');
      }
      if (stewardPlanMatch[2] === 'approve') {
        const overrides = Array.isArray(body.overrides) ? body.overrides : undefined;
        const rememberScope = body.rememberScope !== undefined
          ? (body.rememberScope as 'none' | 'thread' | 'global')
          : undefined;
        const rememberPresetId = typeof body.rememberPresetId === 'string' ? body.rememberPresetId : undefined;
        const rememberPresetName = typeof body.rememberPresetName === 'string' ? body.rememberPresetName : undefined;
        return sendJson(
          res,
          200,
          await deps.stewardLedger.dispatch.approvePlan(planId, overrides, {
            detailVersion,
            rememberScope,
            rememberPresetId,
            rememberPresetName,
          }),
        );
      }
      const reason = typeof body.reason === 'string' ? body.reason : undefined;
      return sendJson(res, 200, deps.stewardLedger.dispatch.rejectPlan(planId, reason, detailVersion));
    }

    if (method === 'POST' && path === '/api/steward/handoff') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward handoff unavailable');
      const body = await readJson(req);
      return sendJson(res, 200, await deps.stewardLedger.dispatch.sessionHandoff({
        mode: body.mode,
        title: typeof body.title === 'string' ? body.title : undefined,
        objective: typeof body.objective === 'string' ? body.objective : undefined,
        message: typeof body.message === 'string' ? body.message : undefined,
        doneWhen: body.doneWhen,
        readonly: body.readonly === true,
        cwd: typeof body.cwd === 'string' ? body.cwd : undefined,
        repo: typeof body.repo === 'string' ? body.repo : undefined,
        agent: typeof body.agent === 'string' ? body.agent : undefined,
        model: typeof body.model === 'string' ? body.model : null,
        effort: typeof body.effort === 'string' ? body.effort : null,
        permissionMode: typeof body.permissionMode === 'string' ? body.permissionMode : undefined,
        workspace: body.workspace,
        ownerStep: body.ownerStep ?? null,
        requireApproval: typeof body.requireApproval === 'boolean' ? body.requireApproval : undefined,
        targetKind: body.targetKind,
        targetId: typeof body.targetId === 'string' ? body.targetId : undefined,
        expectedLastTurnId: body.expectedLastTurnId,
        queue: body.queue === true,
        returnRoute: body.returnRoute ?? null,
        clientRequestId: typeof body.clientRequestId === 'string' ? body.clientRequestId : undefined,
      }));
    }

    const stewardAgentMatch = /^\/api\/steward\/agents\/([^/]+)\/(send|interrupt)$/.exec(path);
    if (method === 'POST' && stewardAgentMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward agent control unavailable');
      const threadId = decodeURIComponent(stewardAgentMatch[1]!);
      if (stewardAgentMatch[2] === 'interrupt') {
        const body = await readJson(req);
        if (!body || typeof body !== 'object' || Array.isArray(body) ||
            (body.expectedAlertId !== undefined && typeof body.expectedAlertId !== 'string')) {
          throw new HttpError(400, 'invalid_alert_action');
        }
        const expectedAlertId = body.expectedAlertId as string | undefined;
        const authorize = expectedAlertId !== undefined
          ? () => deps.stewardLedger!.supervision.assertInterruptAlert(threadId, expectedAlertId)
          : undefined;
        return sendJson(res, 200, await deps.stewardLedger.dispatch.agentInterrupt(threadId, authorize));
      }
      const body = await readJson(req);
      return sendJson(res, 200, await deps.stewardLedger.dispatch.agentSend({
        threadId,
        message: typeof body.message === 'string' ? body.message : typeof body.text === 'string' ? body.text : '',
        expectedLastTurnId: body.expectedLastTurnId,
        queue: body.queue === true,
      }));
    }

    if (method === 'GET' && path === '/api/steward/surface') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward surface unavailable');
      const core = deps.coreUrl ?? deps.loopx?.coreEndpoint;
      const goalId = url.searchParams.get('goalId');
      const parentThreadId = url.searchParams.get('parentThreadId');
      return sendJson(
        res,
        200,
        await deps.stewardLedger.inbox.surface({
          ...(url.searchParams.get('planDetails') === 'summary' ? { planDetails: 'summary' } : {}),
          ...(core !== undefined ? { coreUrl: core } : {}),
          ...(goalId ? { goalId } : {}),
          ...(parentThreadId ? { parentThreadId } : {}),
        }),
      );
    }

    if (path === '/api/steward/concerns') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward concerns unavailable');
      if (method === 'GET') {
        const status = url.searchParams.get('status') as NonNullable<Parameters<typeof deps.stewardLedger.inbox.listConcerns>[0]>['status'];
        const limit = url.searchParams.has('limit') ? Number(url.searchParams.get('limit')) : undefined;
        return sendJson(res, 200, { concerns: deps.stewardLedger.inbox.listConcerns({ status: status || null, limit }) });
      }
      if (method === 'POST') {
        const body = await readJson(req);
        return sendJson(res, 201, deps.stewardLedger.inbox.createConcern({
          title: typeof body.title === 'string' ? body.title : '',
          conditionSummary: typeof body.conditionSummary === 'string' ? body.conditionSummary : undefined,
          targetThreadId: typeof body.targetThreadId === 'string' ? body.targetThreadId : null,
          originLaneKey: typeof body.originLaneKey === 'string' ? body.originLaneKey : undefined,
        }));
      }
    }

    const stewardConcernMatch = /^\/api\/steward\/concerns\/([^/]+)\/(report|ack|cancel)$/.exec(path);
    if (method === 'POST' && stewardConcernMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward concerns unavailable');
      const concernId = decodeURIComponent(stewardConcernMatch[1]!);
      if (stewardConcernMatch[2] === 'ack') {
        return sendJson(res, 200, deps.stewardLedger.inbox.acknowledgeConcern(concernId));
      }
      if (stewardConcernMatch[2] === 'cancel') {
        return sendJson(res, 200, deps.stewardLedger.inbox.cancelConcern(concernId));
      }
      const body = await readJson(req);
      return sendJson(res, 200, deps.stewardLedger.inbox.reportConcern({
        id: concernId,
        summary: typeof body.summary === 'string' ? body.summary : '',
        evidence: typeof body.evidence === 'string' ? body.evidence : null,
      }));
    }

    if (path === '/api/steward/followups') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward followups unavailable');
      if (method === 'GET') {
        const status = url.searchParams.get('status') as NonNullable<Parameters<typeof deps.stewardLedger.inbox.listFollowups>[0]>['status'];
        const limit = url.searchParams.has('limit') ? Number(url.searchParams.get('limit')) : undefined;
        return sendJson(res, 200, { followups: deps.stewardLedger.inbox.listFollowups({ status: status || null, limit }) });
      }
      if (method === 'POST') {
        const body = await readJson(req);
        return sendJson(res, 201, deps.stewardLedger.inbox.scheduleFollowup({
          prompt: typeof body.prompt === 'string' ? body.prompt : '',
          afterMinutes: typeof body.afterMinutes === 'number' ? body.afterMinutes : undefined,
          dueAt: typeof body.dueAt === 'string' ? body.dueAt : undefined,
          everyMinutes: typeof body.everyMinutes === 'number' ? body.everyMinutes : null,
          threadId: typeof body.threadId === 'string' ? body.threadId : null,
        }));
      }
    }

    const stewardFollowupMatch = /^\/api\/steward\/followups\/([^/]+)\/(ack|cancel)$/.exec(path);
    if (method === 'POST' && stewardFollowupMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward followups unavailable');
      const followupId = decodeURIComponent(stewardFollowupMatch[1]!);
      if (stewardFollowupMatch[2] === 'ack') {
        const body = await readJson(req);
        const expectedDueAt =
          typeof body.expectedDueAt === 'string'
            ? body.expectedDueAt
            : typeof body.dueAt === 'string'
              ? body.dueAt
              : null;
        return sendJson(res, 200, deps.stewardLedger.inbox.ackFollowup(followupId, { expectedDueAt }));
      }
      return sendJson(res, 200, deps.stewardLedger.inbox.cancelFollowup(followupId));
    }

    if (method === 'GET' && path === '/api/steward/supervision') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward supervision unavailable');
      return sendJson(res, 200, deps.stewardLedger.supervision.status());
    }

    if (method === 'GET' && path === '/api/steward/budget') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward budget unavailable');
      const threadId = url.searchParams.get('threadId')?.trim() || '';
      const taskId = url.searchParams.get('taskId')?.trim() || '';
      const planId = url.searchParams.get('planId')?.trim() || '';
      const provided = [threadId, taskId, planId].filter(Boolean);
      if (provided.length !== 1) {
        throw new HttpError(400, 'specify exactly one of threadId, taskId, or planId');
      }
      const guard = deps.stewardLedger.budget;
      if (planId) {
        const plan = guard.inspectPlan(planId);
        if (!plan) throw new HttpError(404, `plan not found: ${planId}`);
        return sendJson(res, 200, plan);
      }
      if (taskId) {
        const task = guard.inspectTask(taskId);
        if (!task) throw new HttpError(404, `task not found: ${taskId}`);
        return sendJson(res, 200, task);
      }
      if (!guard.hasThread(threadId)) throw new HttpError(404, `thread not found: ${threadId}`);
      return sendJson(res, 200, guard.inspectThread(threadId));
    }

    if (method === 'GET' && path === '/api/steward/supervision/grants') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward supervision unavailable');
      return sendJson(res, 200, {
        grants: deps.stewardLedger.supervision.listTaskGrants({
          activeOnly: url.searchParams.get('activeOnly') === 'true',
          taskId: url.searchParams.get('taskId')?.trim(),
        }),
      });
    }

    const stewardSupervisionGrantMatch = /^\/api\/steward\/tasks\/([^/]+)\/supervision\/(grant|revoke)$/.exec(path);
    if (method === 'POST' && stewardSupervisionGrantMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward supervision unavailable');
      const taskId = decodeURIComponent(stewardSupervisionGrantMatch[1]!);
      const body = await readJson(req).catch(() => ({} as Record<string, unknown>));
      if (stewardSupervisionGrantMatch[2] === 'revoke') {
        return sendJson(
          res,
          200,
          deps.stewardLedger.supervision.revokeTaskSupervision(
            taskId,
            typeof body.reason === 'string' ? body.reason : undefined,
          ),
        );
      }
      return sendJson(
        res,
        200,
        deps.stewardLedger.supervision.grantTaskSupervision(taskId, {
          actions: Array.isArray(body.actions) ? body.actions : undefined,
          scopeCwd: typeof body.scopeCwd === 'string' ? body.scopeCwd : undefined,
        }),
      );
    }

    if (method === 'GET' && path === '/api/steward/supervision/loop') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward supervision unavailable');
      const goalId = url.searchParams.get('goalId')?.trim() || null;
      const parentThreadId = url.searchParams.get('parentThreadId')?.trim() || null;
      const scope = deps.stewardLedger.dispatch.resolveMainScope({ goalId, parentThreadId });
      const policy = deps.stewardLedger.supervision.getLoopSupervisionPolicy(scope);
      if (!policy) throw new HttpError(400, 'loop_scope_required');
      return sendJson(res, 200, policy);
    }

    if (method === 'POST' && path === '/api/steward/supervision/loop') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward supervision unavailable');
      const body = await readJson(req);
      if (typeof body.enabled !== 'boolean') throw new HttpError(400, 'invalid_loop_supervision_enabled');
      const source = body.source === 'chat_input' ? 'chat_input' : body.source === 'top_bar' ? 'top_bar' : undefined;
      return sendJson(
        res,
        200,
        deps.stewardLedger.supervision.setLoopAutoSupervision({
          goalId: typeof body.goalId === 'string' ? body.goalId : null,
          parentThreadId: typeof body.parentThreadId === 'string' ? body.parentThreadId : null,
          enabled: body.enabled,
          reason: typeof body.reason === 'string' ? body.reason : undefined,
          source,
        }),
      );
    }

    if (method === 'POST' && path === '/api/steward/supervision/tick') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward supervision unavailable');
      return sendJson(res, 200, await deps.stewardLedger.supervision.tick());
    }

    const stewardQuestionMatch = /^\/api\/steward\/supervision\/questions\/([^/]+)\/(answer|dismiss)$/.exec(path);
    if (method === 'POST' && stewardQuestionMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward supervision unavailable');
      const threadId = decodeURIComponent(stewardQuestionMatch[1]!);
      if (stewardQuestionMatch[2] === 'dismiss') {
        return sendJson(res, 200, deps.stewardLedger.supervision.dismissFreeTextQuestion(threadId));
      }
      const body = await readJson(req);
      return sendJson(
        res,
        200,
        await deps.stewardLedger.supervision.answerFreeTextQuestion(
          threadId,
          typeof body.answer === 'string' ? body.answer : '',
        ),
      );
    }

    const stewardAlertMatch = /^\/api\/steward\/supervision\/alerts\/([^/]+)\/dismiss$/.exec(path);
    if (method === 'POST' && stewardAlertMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward supervision unavailable');
      const threadId = decodeURIComponent(stewardAlertMatch[1]!);
      const body = await readJson(req);
      if (!body || typeof body !== 'object' || Array.isArray(body) ||
          (body.expectedAlertId !== undefined && typeof body.expectedAlertId !== 'string') ||
          (body.resumeAuthFence !== undefined && typeof body.resumeAuthFence !== 'boolean')) {
        throw new HttpError(400, 'invalid_alert_action');
      }
      return sendJson(
        res,
        200,
        deps.stewardLedger.supervision.dismissAlert(threadId, {
          expectedAlertId: body.expectedAlertId,
          resumeAuthFence: body.resumeAuthFence === true,
        }),
      );
    }

    const stewardCoreActionDismissMatch = /^\/api\/steward\/core-actions\/([^/]+)\/dismiss$/.exec(path);
    if (method === 'POST' && stewardCoreActionDismissMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward inbox unavailable');
      const proposalId = decodeURIComponent(stewardCoreActionDismissMatch[1]!);
      return sendJson(res, 200, deps.stewardLedger.inbox.dismissCoreAction(proposalId));
    }

    const stewardTaskPromoteMatch = /^\/api\/steward\/tasks\/([^/]+)\/promote-goal$/.exec(path);
    if (method === 'POST' && stewardTaskPromoteMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward promote unavailable');
      const taskId = decodeURIComponent(stewardTaskPromoteMatch[1]!);
      const body = await readJson(req);
      const mode = body.mode !== undefined ? body.mode : typeof body.goalId === 'string' && body.goalId.trim() ? 'attach' : 'create';
      if (body.permission != null && !isLoopxPermission(body.permission)) throw new HttpError(400, 'invalid Goal permission');
      return sendJson(
        res,
        200,
        await deps.stewardLedger.dispatch.promoteTaskToGoal(taskId, {
          mode,
          goalId: typeof body.goalId === 'string' ? body.goalId : undefined,
          title: typeof body.title === 'string' ? body.title : undefined,
          objective: typeof body.objective === 'string' ? body.objective : undefined,
          completion: typeof body.completion === 'string' ? body.completion : undefined,
          boundary: typeof body.boundary === 'string' ? body.boundary : undefined,
          permission: body.permission ?? undefined,
          cwd: typeof body.cwd === 'string' ? body.cwd : undefined,
          agent: typeof body.agent === 'string' ? body.agent : undefined,
          acceptLanguage: typeof req.headers['accept-language'] === 'string' ? req.headers['accept-language'] : undefined,
        }),
      );
    }

    if (method === 'POST' && path === '/api/steward/tasks/review/batch') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward review unavailable');
      const body = await readJson(req);
      return sendJson(res, 200, await deps.stewardLedger.supervision.reviewTasksBatch({
        taskIds: body.taskIds, action: body.action, reason: body.reason, expectedLastTurnIds: body.expectedLastTurnIds,
      }));
    }

    const stewardTaskReviewMatch = /^\/api\/steward\/tasks\/([^/]+)\/(review|reviews)$/.exec(path);
    if (stewardTaskReviewMatch) {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward review unavailable');
      const taskId = decodeURIComponent(stewardTaskReviewMatch[1]!);
      if (method === 'GET' && stewardTaskReviewMatch[2] === 'reviews') {
        const rawLimit = url.searchParams.get('limit');
        const limit = rawLimit ? Number(rawLimit) : undefined;
        return sendJson(res, 200, { reviews: deps.stewardLedger.supervision.listTaskReviews(taskId, limit) });
      }
      if (method === 'POST' && stewardTaskReviewMatch[2] === 'review') {
        const body = await readJson(req);
        if (body.expectedLastTurnId !== undefined) {
          deps.stewardLedger.supervision.assertReviewTurn(taskId, body.expectedLastTurnId);
        }
        if (body.action === 'accept' || body.action === 'rework') {
          return sendJson(
            res,
            200,
            await deps.stewardLedger.supervision.resolveEscalatedReview(
              taskId,
              body.action,
              typeof body.feedback === 'string' ? body.feedback : undefined,
            ),
          );
        }
        return sendJson(
          res,
          200,
          await deps.stewardLedger.supervision.reviewTask(taskId, {
            verdict: body.verdict === 'accepted' || body.verdict === 'rework' ? body.verdict : undefined,
            summary: typeof body.summary === 'string' ? body.summary : undefined,
            findings: Array.isArray(body.findings) ? body.findings : undefined,
            forceEscalate: body.forceEscalate === true,
            recordMemory: body.recordMemory !== false,
          }),
        );
      }
    }

    if (path === '/api/steward/memory') {
      if (!deps.stewardLedger) throw new HttpError(404, 'steward memory unavailable');
      if (method === 'GET') {
        const projectRoot = url.searchParams.get('projectRoot') ?? url.searchParams.get('cwd');
        const rawKind = url.searchParams.get('kind');
        const kind = rawKind === 'outcome' || rawKind === 'decision' || rawKind === 'pitfall' ? rawKind : null;
        const rawLimit = url.searchParams.get('limit');
        const limit = rawLimit ? Number(rawLimit) : undefined;
        return sendJson(res, 200, {
          entries: deps.stewardLedger.supervision.memory.list({ projectRoot, kind, limit }),
        });
      }
      if (method === 'POST') {
        const body = await readJson(req);
        const rawKind = typeof body.kind === 'string' ? body.kind : 'outcome';
        if (rawKind !== 'outcome' && rawKind !== 'decision' && rawKind !== 'pitfall') {
          throw new HttpError(400, `invalid_memory_kind:${rawKind}`);
        }
        const projectRoot = typeof body.projectRoot === 'string' ? body.projectRoot : typeof body.cwd === 'string' ? body.cwd : '';
        if (!projectRoot.trim()) throw new HttpError(400, 'memory_project_root_required');
        return sendJson(
          res,
          201,
          deps.stewardLedger.supervision.memory.record({
            projectRoot,
            taskId: typeof body.taskId === 'string' ? body.taskId : null,
            threadId: typeof body.threadId === 'string' ? body.threadId : null,
            turnId: typeof body.turnId === 'string' ? body.turnId : null,
            kind: rawKind,
            summary: typeof body.summary === 'string' ? body.summary : '',
            detail: typeof body.detail === 'string' ? body.detail : null,
            artifacts: Array.isArray(body.artifacts) ? body.artifacts : undefined,
            verification: body.verification === 'agent_reported' ? 'agent_reported' : 'steward_accepted',
          }),
        );
      }
    }

    // GET /api/machine-usage?hours=1|24|168&model=&launcher=: this machine's tokens by minute,
    // model and launcher, read off the agents' own transcripts.
    if (method === 'GET' && path === '/api/machine-usage') {
      if (!machineUsage) throw new HttpError(404, 'this daemon does not meter machine usage');
      const hours = Number(url.searchParams.get('hours') ?? 24);
      return sendJson(res, 200, machineUsage.report(hours, url.searchParams.get('model'), url.searchParams.get('launcher')));
    }

    // POST /api/threads/import: turn an existing agent session into a thread. The person asked for
    // this one, so a session from outside the workdirs brings its directory in.
    if (method === 'POST' && path === '/api/threads/import') {
      const body = await readJson(req);
      return sendJson(res, 201, await manager.importSession({ agent: body.agent, sessionId: body.sessionId, addDirectory: true }));
    }

    // GET /api/worktree-options?cwd=: whether a new thread there could start in a git worktree
    if (method === 'GET' && path === '/api/worktree-options') {
      return sendJson(res, 200, await manager.worktreeOptions(url.searchParams.get('cwd')));
    }

    // GET /api/threads, POST /api/threads
    if (method === 'GET' && path === '/api/threads/subagents') {
      const rawIds = url.searchParams.get('ids');
      const ids = rawIds === null ? undefined : rawIds.split(',').map(id => id.trim()).filter(Boolean).slice(0, 64);
      return sendJson(res, 200, await manager.listThreadSubagents(ids));
    }
    if (path === '/api/threads') {
      if (method === 'GET') {
        return sendJson(res, 200, manager.listThreads({ archived: url.searchParams.get('archived') === '1' }));
      }
      if (method === 'POST') {
        const body = await readJson(req);
        return sendJson(
          res,
          201,
          await manager.createThread({
            agent: body.agent,
            cwd: body.cwd,
            title: body.title,
            workMode: body.workMode,
            permissionMode: body.permissionMode,
            model: body.model,
            effort: body.effort,
            speed: body.speed,
            sectionId: body.sectionId,
            worktree: body.worktree === true,
            scratch: body.scratch === true,
            ...(typeof body.forkGroup === 'string' && body.forkGroup ? { forkGroup: body.forkGroup } : {}),
            ...(body.forkKind === 'fork' || body.forkKind === 'handoff' || body.forkKind === 'ask' ? { forkKind: body.forkKind } : {}),
          }),
        );
      }
    }

    // Sections: user-made groups for the sidebar.
    if (path === '/api/sections') {
      if (method === 'GET') return sendJson(res, 200, manager.listSections());
      if (method === 'POST') return sendJson(res, 201, manager.createSection((await readJson(req)).name));
    }
    if (parts[1] === 'sections' && parts[2] && !parts[3]) {
      if (method === 'PATCH') return sendJson(res, 200, manager.renameSection(parts[2], (await readJson(req)).name));
      if (method === 'DELETE') {
        manager.deleteSection(parts[2]);
        res.writeHead(204).end();
        return;
      }
    }

    if (path === '/api/pets' && method === 'GET') return sendJson(res, 200, pets.status());
    if (path === '/api/pets/install' && method === 'POST') {
      // Answers at once; the page polls the status while the frames arrive.
      void pets.install().catch(() => undefined);
      return sendJson(res, 202, pets.status());
    }

    // Plan page: the user's own long-lived list, linked to threads.
    if (path === '/api/todos') {
      if (method === 'GET') {
        const counts = manager.personal.proactive.counts();
        const todos = manager.listTodos();
        const stages = todoStages(manager, todos);
        const unconfirmed = manager.personal.store.unconfirmedWorkerCounts();
        return sendJson(res, 200, todos.map(todo => ({ ...todo,
          ...(unconfirmed.has(todo.id) ? { unconfirmedWorkerDeliveries: unconfirmed.get(todo.id) } : {}), proactiveRunCount: counts[todo.id] ?? 0, stage: stages.get(todo.id) ?? null })));
      }
      if (method === 'POST') {
        const body = await readJson(req);
        return sendJson(res, 201, manager.createTodo(body.text, body.parentId, body));
      }
    }
    if (parts[1] === 'todos' && parts[2] && !parts[3]) {
      if (method === 'PATCH') {
        const body = await readJson(req);
        return sendJson(res, 200, manager.updateTodo(parts[2], body));
      }
      if (method === 'DELETE') {
        manager.deleteTodo(parts[2], url.searchParams.has('rev') ? Number(url.searchParams.get('rev')) : undefined);
        res.writeHead(204).end();
        return;
      }
    }
    if (parts[1] === 'todos' && parts[2] && parts[3] === 'move' && method === 'POST') {
      const body = await readJson(req);
      manager.moveTodo(parts[2], body);
      res.writeHead(204).end();
      return;
    }
    if (parts[1] === 'todos' && parts[2] && parts[3] === 'threads') {
      if (method === 'POST') {
        const body = await readJson(req);
        manager.linkTodoThread(parts[2], body.threadId, body.rev);
        res.writeHead(204).end();
        return;
      }
      if (method === 'DELETE') {
        manager.unlinkTodoThread(parts[2], url.searchParams.get('threadId'), url.searchParams.has('rev') ? Number(url.searchParams.get('rev')) : undefined);
        res.writeHead(204).end();
        return;
      }
    }

    // Scheduled tasks: CRUD, manual run, run history, and a cron preview for the form.
    if (scheduler && parts[0] === 'api' && parts[1] === 'schedules') {
      if (method === 'GET' && !parts[2]) return sendJson(res, 200, scheduler.list());
      if (method === 'POST' && !parts[2]) return sendJson(res, 201, await scheduler.create(await readJson(req)));
      if (method === 'POST' && parts[2] === 'preview' && !parts[3]) {
        const body = await readJson(req);
        return sendJson(res, 200, scheduler.preview(body.cron, body.timezone));
      }
      if (method === 'GET' && parts[2] && parts[3] === 'runs' && !parts[4]) {
        const tail = Number(url.searchParams.get('tail'));
        return sendJson(res, 200, scheduler.runs(parts[2], Number.isFinite(tail) && tail > 0 ? tail : undefined));
      }
      if (method === 'POST' && parts[2] && parts[3] === 'run' && !parts[4]) return sendJson(res, 202, await scheduler.runNow(parts[2]));
      if (method === 'PATCH' && parts[2] && !parts[3]) return sendJson(res, 200, await scheduler.update(parts[2], await readJson(req)));
      if (method === 'DELETE' && parts[2] && !parts[3]) {
        scheduler.remove(parts[2]);
        res.writeHead(204).end();
        return;
      }
    }

    // GET /api/desktop: whether this machine shows a desktop (a VNC server is found on it)
    if (method === 'GET' && path === '/api/desktop') {
      const target = await desktop?.find();
      return sendJson(res, 200, target ? { available: true, port: target.port } : { available: false });
    }
    // GET /api/desktop/ticket?host=: a signed address for the desktop's WebSocket, on this machine or
    // another one. The hub signs and checks it: a machine behind it trusts its own socket.
    if (method === 'GET' && path === '/api/desktop/ticket') {
      if (!desktop) throw new HttpError(501, 'the desktop is not enabled');
      const host = url.searchParams.get('host');
      if (host && !hosts?.list().some((h) => h.id === host)) throw new HttpError(404, 'machine not found');
      const wsPath = host ? `/api/hosts/${encodeURIComponent(host)}/proxy/desktop/vnc` : '/api/desktop/vnc';
      return sendJson(res, 200, { url: `${wsPath}?${desktop.ticket(token, wsPath)}` });
    }

    // Web terminals: a real PTY each, output over SSE and keystrokes over POST.
    if (terminals) {
      if (path === '/api/terminals') {
        if (method === 'GET') return sendJson(res, 200, terminals.list());
        if (method === 'POST') {
          const body = await readJson(req);
          return sendJson(res, 201, terminals.create(body.cwd));
        }
      }
      if (parts[1] === 'terminals' && parts[2] && !parts[3]) {
        if (method === 'DELETE') {
          terminals.kill(parts[2]);
          res.writeHead(204).end();
          return;
        }
      }
      if (parts[1] === 'terminals' && parts[2] && parts[3] === 'input' && method === 'POST') {
        const body = await readJson(req);
        terminals.input(parts[2], body.data);
        res.writeHead(204).end();
        return;
      }
      if (parts[1] === 'terminals' && parts[2] && parts[3] === 'size' && method === 'POST') {
        const body = await readJson(req);
        terminals.resize(parts[2], body.cols, body.rows);
        res.writeHead(204).end();
        return;
      }
      if (method === 'GET' && parts[1] === 'terminals' && parts[2] && parts[3] === 'stream') {
        terminals.get(parts[2]); // 404 before opening the stream
        openSse(res);
        // Synchronous replay: no frame can slip in between the backlog and the subscription.
        const off = terminals.subscribe(parts[2], (ev) => writeTerminalEvent(res, ev));
        return finishStream(req, res, off);
      }
    }

    // GET /api/stream: lightweight stream of thread-list changes.
    if (method === 'GET' && path === '/api/stream') {
      openSse(res);
      const offThreads = manager.subscribe((ev) => {
        if (GLOBAL_EVENT_TYPES.has(ev.type)) writeEvent(res, ev);
      });
      const offActivity = localSessions?.isEnabled() ? deps.loopx?.watchManagedActivity() : undefined;
      // Schedule changes ride the same stream: the list page refreshes like the thread list does.
      const offSchedules = scheduler?.subscribe(() =>
        writeEvent(res, { threadId: '', seq: 0, turnId: null, type: 'schedules.changed', ts: new Date().toISOString(), data: {} }),
      );
      // So does the extension list: an install on one device shows up on the others.
      const offExtensions = extensions?.onChange(() =>
        writeEvent(res, { threadId: '', seq: 0, turnId: null, type: 'extensions.changed', ts: new Date().toISOString(), data: {} }),
      );
      const offGoals = deps.loopx?.inlineTurns?.subscribe(goalId =>
        writeEvent(res, { threadId: '', seq: 0, turnId: null, type: 'goal_inline_turns.updated', ts: new Date().toISOString(), data: { goalId } }));
      const goals = url.searchParams.getAll('goalId');
      const offSurfaces = subscribeSurfaces(goals.length === 1 ? goals[0] : undefined, data =>
        writeEvent(res, { threadId: '', seq: 0, turnId: null, type: 'goal_surface.changed', ts: new Date().toISOString(), data }));
      return finishStream(req, res, () => {
        offGoals?.();
        offSurfaces();
        offThreads();
        offActivity?.();
        offSchedules?.();
        offExtensions?.();
      });
    }

    if (parts[0] === 'api' && parts[1] === 'teams') {
      const teams = manager.coordination?.definitions;
      if (!teams) throw new HttpError(501, '团队服务未启用');
      const id = parts[2], sub = parts[3];
      if (!id && method === 'GET') return sendJson(res, 200, teams.list().map(({ id, name, description, entry, members }) => {
        const recipient = members.find(m => m.name === entry)!;
        return { id, name, description, entry, memberCount: members.length, entryAgent: recipient.agent, entryModel: recipient.model ?? null };
      }));
      if (!id && method === 'POST') return sendJson(res, 201, teams.save(await readJson(req)));
      if (id === 'template' && method === 'GET') return sendJson(res, 200, await teams.template());
      if (id === 'import' && method === 'POST') return sendJson(res, 201, teams.import(await readJson(req)));
      if (id && !sub && method === 'GET') return sendJson(res, 200, teams.get(id));
      if (id && !sub && method === 'PUT') return sendJson(res, 200, teams.save(await readJson(req), id));
      if (id && !sub && method === 'DELETE') { teams.remove(id); res.writeHead(204).end(); return; }
      if (id && sub === 'export' && method === 'GET') return sendJson(res, 200, teams.export(id));
      if (id && sub === 'tasks' && method === 'POST') {
        const body = await readJson(req, MAX_TURN_BODY);
        return sendJson(res, 202, await teams.dispatch({ teamId: id, text: body.text, images: body.images, references: body.references, cwd: body.cwd, source: { kind: body.source?.kind === 'web' ? 'web' : body.source?.kind === 'cli' ? 'cli' : 'http' } }, true));
      }
      throw new HttpError(404, 'not found');
    }

    // /api/threads/:id ...
    if (parts[0] === 'api' && parts[1] === 'threads' && parts[2]) {
      const threadId = parts[2];
      const sub = parts[3];

      if (method === 'GET' && sub === 'subagents' && parts.length === 4) {
        return sendJson(res, 200, { threadId, subagents: await manager.threadSubagents(threadId) });
      }
      if (method === 'GET' && sub === 'subagents' && parts[4] === 'history' && parts.length === 5) {
        return sendJson(res, 200, await manager.threadSubagentHistoryQuery(threadId, {
          callId: url.searchParams.get('callId'),
          conversationId: url.searchParams.get('conversationId'),
        }));
      }
      if (method === 'GET' && sub === 'subagents' && parts[4] && parts[5] === 'history' && parts.length === 6) {
        let conversationId: string;
        try {
          conversationId = decodeURIComponent(parts[4]);
        } catch {
          throw new HttpError(400, 'invalid subagent conversation id');
        }
        return sendJson(res, 200, await manager.threadSubagentHistory(threadId, conversationId));
      }

      if (sub === 'preview-notes') {
        if (!parts[4] && method === 'GET') return sendJson(res, 200, manager.previewNotes.list(threadId, url.searchParams.get('page')));
        if (!parts[4] && method === 'POST') return sendJson(res, 201, manager.previewNotes.create(threadId, await readJson(req, 32768)));
        if (parts[4] === 'send' && !parts[5] && method === 'POST') return sendJson(res, 202, await manager.previewNotes.send(threadId, await readJson(req, 8192)));
        if (parts[4] && !parts[5] && method === 'GET') return sendJson(res, 200, manager.previewNotes.read(threadId, parts[4]));
        if (parts[4] && !parts[5] && method === 'DELETE') { manager.previewNotes.remove(threadId, parts[4]); res.writeHead(204).end(); return; }
        throw new HttpError(404, 'not found');
      }

      // GET /api/threads/:id/coordination/result/:deliveryId: the hub's copy of a remote member's
      // result file. It is text the member wrote, so it downloads instead of rendering as a page.
      if (method === 'GET' && sub === 'coordination' && parts[4] === 'result' && parts[5]) {
        manager.threadView(threadId);
        const collaboration = manager.coordination;
        if (!collaboration) throw new HttpError(501, '此 daemon 尚未启用协作');
        const file = collaboration.resultFile(threadId, parts[5]);
        res.writeHead(200, {
          'Content-Type': 'text/markdown; charset=utf-8',
          'Content-Length': file.size,
          'Content-Disposition': `attachment; filename="${file.name.replace(/[^\x20-\x7e]/g, '_')}"`,
          'Cache-Control': 'no-store',
          'X-Content-Type-Options': 'nosniff',
        });
        createReadStream(file.path).pipe(res);
        return;
      }

      if (sub === 'coordination') {
        manager.threadView(threadId);
        const collaboration = manager.coordination;
        if (!collaboration) throw new HttpError(501, '此 daemon 尚未启用协作');
        if (method === 'GET') return sendJson(res, 200, collaboration.view(threadId));
        if (method === 'POST') {
          const body = await readJson(req);
          if (body.action === 'confirm') return sendJson(res, 200, await collaboration.confirm(threadId));
          if (body.action === 'resume') return sendJson(res, 200, await collaboration.resume(threadId));
          if (body.action === 'permission') return sendJson(res, 200, await collaboration.setPermission(threadId, body.permission));
          if (body.action === 'defaults') return sendJson(res, 200, await collaboration.setDefaults(threadId, body.defaults));
          if (body.action === 'stop') { await manager.cancelTurn(threadId); return sendJson(res, 200, collaboration.view(threadId)); }
          return sendJson(res, 200, await collaboration.enable(threadId, body));
        }
      }
      if (method === 'GET' && sub === 'oar-status' && parts.length === 4) {
        return sendJson(res, 200, { ok: true, thread_id: threadId, observation: await manager.threadOarStatus(threadId) });
      }
      if (method === 'GET' && !sub) return sendJson(res, 200, manager.threadView(threadId));

      if (method === 'DELETE' && !sub) {
        await manager.deleteThread(threadId, {
          agentSession: url.searchParams.get('agentSession') === '1',
          worktree: url.searchParams.get('worktree') === '1',
          force: url.searchParams.get('force') === '1',
          ifEmpty: url.searchParams.get('ifEmpty') === '1',
        });
        res.writeHead(204).end();
        return;
      }

      if (method === 'PATCH' && !sub) {
        const body = await readJson(req);
        return sendJson(
          res,
          200,
          await manager.updateThread(threadId, {
            rememberModelChoice: body.rememberModelChoice,
            title: body.title,
            pinned: body.pinned,
            workMode: body.workMode,
            permissionMode: body.permissionMode,
            model: body.model,
            effort: body.effort,
            speed: body.speed,
            archived: body.archived,
            sectionId: body.sectionId,
            unread: body.unread,
            snoozedUntil: body.snoozedUntil,
            done: body.done,
            stage: body.stage,
            forkGroup: body.forkGroup,
            forkKind: body.forkKind,
            forkTag: body.forkTag,
          }),
        );
      }

      if (method === 'GET' && sub === 'history') {
        const history = manager.history(threadId);
        const positive = (value: string | null, optional = false): number | undefined => {
          if (value === null && optional) return undefined;
          const n = Number(value);
          if (!Number.isSafeInteger(n) || n < 1) throw new HttpError(400, 'invalid history cursor');
          return n;
        };
        if (!parts[4] && url.searchParams.get('head') === '1') return sendJson(res, 200, { snapshotSeq: history.latest(threadId) });
        if (!parts[4]) return sendJson(res, 200, await history.page(threadId, positive(url.searchParams.get('before'), true), positive(url.searchParams.get('after'), true), url.searchParams.get('forward') === '1'));
        if (parts[4] === 'voice') return sendJson(res, 200, history.voiceText(threadId, url.searchParams.get('session') ?? '', positive(url.searchParams.get('cursor'), true)));
        if (parts[4] !== 'summary' && parts[4] !== 'work' && parts[4] !== 'detail' && parts[4] !== 'tool-output') throw new HttpError(404, 'history resource not found');
        const turn = url.searchParams.get('turn');
        if (!turn) throw new HttpError(400, 'turn is required');
        if (parts[4] === 'summary') return sendJson(res, 200, history.summaryText(threadId, turn, positive(url.searchParams.get('cursor'), true), positive(url.searchParams.get('version'), true)));
        const id = positive(url.searchParams.get('id'))!;
        const cursor = positive(url.searchParams.get('cursor'), true);
        const version = positive(url.searchParams.get('version'), true);
        if (cursor !== undefined && version === undefined) throw new HttpError(400, 'version is required to continue');
        if (parts[4] === 'work') return sendJson(res, 200, await history.work(threadId, turn, id, cursor, version));
        if (parts[4] === 'detail') {
          const detail = await history.detail(threadId, turn, id, cursor, version, url.searchParams.get('path') ?? undefined) as Record<string, unknown>;
          detail.fullAvailable = manager.canReadToolOutput(threadId);
          return sendJson(res, 200, detail);
        }
        if (parts[4] === 'tool-output') return sendJson(res, 200, await manager.threadToolOutput(threadId, turn, id));
        throw new HttpError(404, 'history resource not found');
      }

      if (method === 'GET' && sub === 'events') {
        // ?tail: the newest turns, what a reopened page renders first. ?before=S: the turns just
        // before what the page has. Both begin at a turn's start and merge streamed fragments.
        // ?all: the whole log, fragments merged, for copying a conversation out.
        // Plain ?after=S is the log as stored, one page at a time.
        if (url.searchParams.has('all')) return sendJson(res, 200, manager.listEventsSince(threadId, 0));
        if (url.searchParams.has('tail')) return sendJson(res, 200, manager.listEventsPage(threadId));
        const before = Number(url.searchParams.get('before') ?? 0) || 0;
        if (before > 0) return sendJson(res, 200, manager.listEventsPage(threadId, before));
        const after = Number(url.searchParams.get('after') ?? 0) || 0;
        return sendJson(res, 200, manager.listEvents(threadId, after));
      }

      if (method === 'GET' && sub === 'trace') {
        // ?turn=ID: that turn; without it, the thread's last one.
        return sendJson(res, 200, manager.turnTrace(threadId, url.searchParams.get('turn') || undefined));
      }

      if (method === 'GET' && sub === 'stats') {
        // Summary numbers for the top-bar readings: per-turn timing from storage, tokens from the
        // native samples, the running turn's progress computed fresh.
        return sendJson(res, 200, manager.threadStats(threadId));
      }

      if (method === 'GET' && sub === 'outputs') {
        // The overview beside the conversation: names and counts only, details are read when opened.
        return sendJson(res, 200, await manager.threadOutputs(threadId));
      }

      if (method === 'GET' && sub === 'system-prompt') {
        return sendJson(res, 200, await manager.threadSystemPrompt(threadId));
      }

      if (method === 'GET' && sub === 'stream') {
        const after = Number(url.searchParams.get('after') ?? 0) || 0;
        manager.getThread(threadId); // 404 before opening the stream
        if (['summary', 'history'].includes(url.searchParams.get('view') ?? '')) {
          const history = manager.history(threadId);
          let buffer: HistoryEvent[] | null = [];
          // Catch up with summaries, then deliver complete live events without waiting for clicks.
          const off = manager.subscribe(ev => {
            if (ev.threadId !== threadId) return;
            if (buffer) buffer.push(ev);
            else writeEvent(res, history.summaryEvent(ev));
          });
          res.once('close', off);
          try {
            const backlog = await history.since(threadId, after);
            if (res.destroyed) return off();
            openSse(res);
            writeEvent(res, { threadId, turnId: null, type: 'history.reset', seq: backlog.snapshotSeq, ts: new Date().toISOString(), data: backlog });
            for (const ev of buffer) if (ev.seq > backlog.snapshotSeq) writeEvent(res, history.summaryEvent(ev));
            buffer = null;
            return finishStream(req, res, off);
          } catch (err) { off(); throw err; }
        }
        openSse(res);
        // Synchronous: no event can slip in between the backlog and the subscription.
        for (const ev of manager.listEventsSince(threadId, after)) writeEvent(res, ev);
        const off = manager.subscribe((ev) => {
          if (ev.threadId === threadId) writeEvent(res, ev);
        });
        return finishStream(req, res, off);
      }

      if (sub === 'goal' && method === 'GET') {
        manager.getThread(threadId);
        return sendJson(res, 200, { goal: await manager.goalView(threadId) });
      }

      if (sub === 'auto-handover') {
        manager.getThread(threadId);
        if (method === 'GET') return sendJson(res, 200, { ...manager.autoHandover.view(threadId), resume: manager.quotaResume.view(threadId), targets: await manager.autoHandover.targets(threadId) });
        if (method === 'PATCH') {
          const body = await readJson(req);
          if (body.resume !== undefined) return sendJson(res, 200, await manager.setResume(threadId, body.resume));
          return sendJson(res, 200, manager.autoHandover.setOverride(threadId, body.enabled));
        }
        if (method === 'DELETE') { manager.autoHandover.cancel(threadId); return sendJson(res, 200, manager.autoHandover.view(threadId)); }
      }
      if (sub === 'collaboration-handover' && method === 'PATCH') {
        return sendJson(res, 200, manager.coordination?.setAutoHandover(threadId, (await readJson(req)).enabled));
      }

      // POST /api/threads/:id/autotitle: the person's 「重新取名」, through the 自动取名 extension.
      if (method === 'POST' && sub === 'autotitle') {
        if (!autotitle) throw new HttpError(501, '此 daemon 没有自动取名扩展');
        return sendJson(res, 200, await autotitle.name(threadId, { apply: true }));
      }
      // GET /api/threads/:id/brief: the facts behind a thread that wants the person (what waits for approval,
      // whether a failed turn changed files, how a finished one ended), for the companion to word.
      if (method === 'GET' && sub === 'brief') return sendJson(res, 200, manager.threadBrief(threadId));
      // POST /api/threads/:id/retry: send the failed ask again, the person's 「接着做」.
      if (method === 'POST' && sub === 'retry') return sendJson(res, 200, await manager.retryFailedTurn(threadId));
      if (method === 'GET' && sub === 'handover') {
        return sendJson(
          res,
          200,
          await manager.handoverSummary(threadId, { carryFailed: true }),
        );
      }

      // POST /api/threads/:id/turns/:turnId/edit: edit an earlier message and send it again from there.
      if (method === 'POST' && sub === 'turns' && parts[4] && parts[5] === 'edit' && !parts[6]) {
        const body = await readJson(req, MAX_TURN_BODY);
        return sendJson(res, 202, await manager.editTurn(threadId, parts[4], {
          text: body.text, images: body.images, videos: body.videos, revision: body.revision, requestId: body.requestId,
        }));
      }

      if (method === 'POST' && sub === 'turns') {
        const body = await readJson(req, MAX_TURN_BODY);
        if (manager.coordination?.metadata(threadId)?.team) {
          const { images } = teamMessage(body);
          const thread = manager.threadView(threadId);
          await manager.checkImages(thread.agent, thread.model, images);
        }
        await manager.coordination?.previewMentions(threadId, typeof body.text === 'string' ? body.text : '', body.mentions, body.collaboration);
        await manager.coordination?.userSpoke(threadId);
        return sendJson(res, 202, await manager.startTurn(threadId, { text: body.text, images: body.images, videos: body.videos, references: body.references, queue: body.queue, mentions: body.mentions, collaboration: body.collaboration, workMode: body.workMode, fromUser: true }));
      }

      if (method === 'POST' && sub === 'videos' && !parts[4]) {
        if (Number(req.headers['content-length']) > MAX_VIDEO_BYTES) throw new HttpError(413, '视频不能超过 100 MB');
        let name: string;
        try { name = decodeURIComponent(String(req.headers['x-file-name'] ?? '')); } catch { throw new HttpError(400, 'invalid file name'); }
        return sendJson(res, 201, await manager.saveVideo(threadId, req, name));
      }

      if (method === 'POST' && sub === 'files' && !parts[4]) {
        if (Number(req.headers['content-length']) > MAX_FILE_BYTES) throw new HttpError(413, '文件不能超过 100 MB');
        let name: string;
        try { name = decodeURIComponent(String(req.headers['x-file-name'] ?? '')); } catch { throw new HttpError(400, 'invalid file name'); }
        return sendJson(res, 201, await manager.saveFile(threadId, req, name));
      }

      // DELETE /api/threads/:id/queue/:queuedId: take back a message that is waiting; it comes back
      // whole (text and images), for putting it in the box to edit
      if (method === 'DELETE' && sub === 'queue' && parts[4] && !parts[5]) {
        return sendJson(res, 200, manager.removeQueued(threadId, parts[4]));
      }

      // POST /api/threads/:id/queue/reorder: reorder messages waiting behind the running turn
      if (method === 'POST' && sub === 'queue' && parts[4] === 'reorder' && !parts[5]) {
        const body = await readJson(req);
        const ids = body && typeof body === 'object' && !Array.isArray(body)
          ? (body as Record<string, unknown>).ids
          : undefined;
        manager.reorderQueued(threadId, ids);
        res.writeHead(204).end();
        return;
      }

      // POST /api/threads/:id/queue/:queuedId/now: interrupt the running turn and send this one next
      if (method === 'POST' && sub === 'queue' && parts[4] && parts[5] === 'now') {
        await manager.sendQueuedNow(threadId, parts[4]);
        res.writeHead(204).end();
        return;
      }

      // GET /api/threads/:id/files?path=: an image the agent made or mentioned. (Without a
      // sub-path: /files/<path> below is the signed preview route of the same name.)
      if (method === 'GET' && sub === 'files' && !parts[4]) {
        const file = manager.getThreadImage(threadId, url.searchParams.get('path'), browseOptions);
        res.writeHead(200, {
          'Content-Type': file.mimeType,
          'Content-Length': file.size,
          // Unlike attachments, these are the agent's working files and can change.
          'Cache-Control': 'private, max-age=30',
          'X-Content-Type-Options': 'nosniff',
          // An SVG is a document that can carry scripts. Opened on its own it runs none of them
          // and reaches nothing of the hub's.
          'Content-Security-Policy': "sandbox; default-src 'none'; style-src 'unsafe-inline'",
        });
        createReadStream(file.path).pipe(res);
        return;
      }

      // GET /api/threads/:id/download?path=: any file the thread may read, for saving or playing it.
      // Range is served (206) so a video can seek and a phone can play it; `?dl=1` forces a save,
      // otherwise a type the browser knows (video, PDF) opens inline.
      if (method === 'GET' && sub === 'download') {
        const path = url.searchParams.get('path');
        // Bearerless clients (video tags and save links) need a path-scoped grant.
        // Link credentials keep the same restricted roots as download-link below.
        if (!authCtx.isPermanentToken && !authCtx.isLinkToken) {
          checkDownloadGrant(token, threadId, typeof path === 'string' ? path : '', url.searchParams.get('exp'), url.searchParams.get('sig'));
        }
        const file = await withCurrentRoots(async () => manager.getThreadDownload(threadId, path, browseOptions));
        serveDownload(req, res, file, url.searchParams.get('dl') === '1');
        return;
      }

      // GET /api/threads/:id/download-link?path=&dl=: a signed address for the download route, for
      // a <video> or a save link, which cannot send the token as a header.
      if (method === 'GET' && sub === 'download-link') {
        const path = url.searchParams.get('path');
        // Resolved once here, so the link is only ever made for a file the thread may read.
        const file = manager.getThreadDownload(threadId, path, browseOptions);
        const grant = makeDownloadGrant(token, threadId, file.path);
        const query = new URLSearchParams({ path: file.path, exp: String(grant.exp), sig: grant.sig });
        if (url.searchParams.get('dl') === '1') query.set('dl', '1');
        return sendJson(res, 200, { url: `/api/threads/${threadId}/download?${query}`, name: file.name, size: file.size, mimeType: file.mimeType });
      }

      // Git is scoped to the authenticated thread's current checkout (or an authorized sibling worktree).
      if (sub === 'git' && !parts[5]) {
        const action = parts[4];
        const worktree = url.searchParams.get('worktree');
        if (method === 'GET' && action === 'worktrees') return sendJson(res, 200, { worktrees: await manager.git.worktrees(threadId) });
        if (method === 'GET' && action === 'status') return sendJson(res, 200, await manager.git.status(threadId, worktree));
        if (method === 'GET' && action === 'branch-diff') return sendJson(res, 200, await manager.git.branchDiff(threadId, worktree, url.searchParams.get('base')));
        if (method === 'GET' && action === 'log') return sendJson(res, 200, await manager.git.log(threadId, url.searchParams.get('head'), Number(url.searchParams.get('skip') ?? 0), worktree));
        if (method === 'GET' && action === 'commit') return sendJson(res, 200, await manager.git.commitFiles(threadId, url.searchParams.get('commit') ?? '', worktree));
        if (method === 'GET' && action === 'diff') return sendJson(res, 200, await manager.git.diff(threadId, url.searchParams.get('path'), url.searchParams.get('staged') === '1', url.searchParams.get('commit'), {
          worktree,
          base: url.searchParams.get('base'),
          fromRef: url.searchParams.get('from'),
          toRef: url.searchParams.get('to'),
        }));
        if (method === 'POST' && (action === 'fetch' || action === 'pull')) return sendJson(res, 200, await manager.git.operate(threadId, action, worktree));
      }

      // GET /api/threads/:id/roots: the folders the file browser can stand on, for the root switcher
      if (method === 'GET' && sub === 'roots') {
        return sendJson(res, 200, manager.threadRoots(threadId, browseOptions));
      }

      // POST /api/threads/:id/paths: what the paths a message names are, in one batch, for the page to link
      // the ones that are there (see ThreadManager.threadPaths).
      if (method === 'POST' && sub === 'paths') {
        return sendJson(res, 200, manager.threadPaths(threadId, (await readJson(req)).paths, browseOptions));
      }

      // GET /api/threads/:id/tree?path=: one folder of the thread's directory, for the file browser
      if (method === 'GET' && sub === 'tree') {
        return sendJson(res, 200, await manager.listThreadDir(threadId, url.searchParams.get('path'), browseOptions));
      }

      // GET /api/threads/:id/find?q=&path=: files under a browse root whose path matches, for the browser's filter
      if (method === 'GET' && sub === 'find') {
        const under = url.searchParams.get('path');
        return sendJson(res, 200, await manager.findThreadFiles(threadId, url.searchParams.get('q') ?? '', under === null ? undefined : under, browseOptions));
      }

      // GET /api/threads/:id/text?path=: a text file's contents, for the file viewer (read only)
      if (method === 'GET' && sub === 'text') {
        return sendJson(res, 200, manager.readThreadText(threadId, url.searchParams.get('path'), browseOptions));
      }

      // PUT /api/threads/:id/writing {stage}: start writing mode or change its stage; DELETE ends it
      if (sub === 'writing' && !parts[4]) {
        if (method === 'PUT') return sendJson(res, 200, manager.setWriting(threadId, (await readJson(req)).stage));
        if (method === 'DELETE') return sendJson(res, 200, manager.endWriting(threadId));
      }

      // PUT /api/threads/:id/writing/text?path= {text, baseHash}: the person's own edit of an article
      if (method === 'PUT' && sub === 'writing' && parts[4] === 'text' && !parts[5]) {
        const body = await readJson(req, 4 * MAX_BODY);
        return sendJson(res, 200, manager.saveWritingText(threadId, url.searchParams.get('path'), body.text, body.baseHash));
      }

      // GET /api/threads/:id/preview-link?path=: where the preview of this file lives, plus the
      // short-lived cookie that opens it. The iframe loads from the preview port and the cookie
      // rides along on every request the page makes under its own path, signature or not.
      if (method === 'GET' && sub === 'preview-link') {
        const { rel } = manager.threadFile(threadId, url.searchParams.get('path'), browseOptions);
        if (!deps.previewPort) throw new HttpError(503, 'the preview port is not available on this daemon');
        const host = (req.headers.host ?? '').replace(/:\d+$/, '');
        if (!host) throw new HttpError(400, 'the request names no host');
        const grant = makeGrant(token, threadId);
        res.setHeader(
          'Set-Cookie',
          `${PREVIEW_COOKIE}=${grant.value}; Path=/api/threads/${threadId}/files; Max-Age=${grant.maxAge}; HttpOnly; SameSite=Lax`,
        );
        const file = rel.split('/').map(encodeURIComponent).join('/');
        return sendJson(res, 200, { url: `http://${host}:${deps.previewPort}/api/threads/${threadId}/files/${file}` });
      }

      // GET /api/threads/:id/files/<path>: the file itself, on the preview port. The cookie from
      // preview-link is the auth here — subresources of a page carry no query string, but a
      // cookie scoped to this thread's path comes along on its own.
      if (method === 'GET' && sub === 'files' && parts[4]) {
        const rel = parts
          .slice(4)
          .map((p) => {
            try {
              return decodeURIComponent(p);
            } catch {
              return p;
            }
          })
          .join('/');
        checkGrant(
          token,
          threadId,
          cookieValue(req.headers.cookie, PREVIEW_COOKIE)
            ?? LEGACY_PREVIEW_COOKIES.map((name) => cookieValue(req.headers.cookie, name)).find(Boolean),
        );
        const { real } = manager.threadFile(threadId, rel);
        const file = readPreviewFile(real);
        let body = file.body;
        const contentType = file.contentType;
        if (contentType.startsWith('text/html')) {
          const injection = '<script src="/api/preview-bridge.js"></script>';
          const html = body.toString('utf8');
          body = Buffer.from(html.includes('</body>') ? html.replace('</body>', injection + '</body>') : html + injection);
        }
        res.writeHead(200, {
          'Content-Type': contentType,
          'X-Content-Type-Options': 'nosniff',
          // Previews are pages an agent may rewrite any minute: what is shown is what is on disk.
          'Cache-Control': 'no-store',
          'Content-Length': body.length,
        });
        res.end(body);
        return;
      }

      // GET /api/threads/:id/attachments/:attachmentId
      if (method === 'GET' && sub === 'attachments' && parts[4]) {
        const file = manager.getAttachment(threadId, parts[4]);
        res.writeHead(200, {
          'Content-Type': file.mimeType,
          'Content-Length': file.size,
          // Attachments never change once stored. "private" keeps them out of shared caches.
          'Cache-Control': 'private, max-age=31536000, immutable',
          'X-Content-Type-Options': 'nosniff',
        });
        createReadStream(file.path).pipe(res);
        return;
      }

      if (method === 'POST' && sub === 'sync') {
        return sendJson(res, 200, await manager.syncThread(threadId));
      }

      if (method === 'GET' && sub === 'fork-options') {
        return sendJson(res, 200, await manager.forkOptions(threadId, { lightweight: url.searchParams.get('lightweight') === '1' }));
      }

      if (method === 'POST' && sub === 'fork') {
        // An empty body copies the whole thread; `turnId` names the turn the copy ends with;
        // `lightweight: true` opens a fresh session on any agent/model with a 0-token progress anchor.
        const body = await readJson(req, MAX_TURN_BODY);
        return sendJson(
          res,
          201,
          await manager.forkThread(threadId, {
            ...(typeof body?.turnId === 'string' ? { turnId: body.turnId } : {}),
            ...(typeof body?.agent === 'string' && body.agent.trim() ? { agent: body.agent.trim() } : {}),
            ...(typeof body?.model === 'string' && body.model ? { model: body.model } : body?.model === null ? { model: null } : {}),
            ...(typeof body?.effort === 'string' && body.effort ? { effort: body.effort } : body?.effort === null ? { effort: null } : {}),
            ...(typeof body?.speed === 'string' && body.speed ? { speed: body.speed } : body?.speed === null ? { speed: null } : {}),
            worktree: body?.worktree === true,
            ...(body?.grouped === true ? { grouped: true } : {}),
            ...(body?.lightweight === true ? { lightweight: true } : {}),
            ...(body?.continueFromSource === true ? { continueFromSource: true } : {}),
            ...(body?.forkKind === 'fork' || body?.forkKind === 'handoff' || body?.forkKind === 'ask' ? { forkKind: body.forkKind } : {}),
            ...(typeof body?.forkTag === 'string' ? { forkTag: body.forkTag } : {}),
            ...(typeof body?.firstMessage === 'string' ? { firstMessage: body.firstMessage } : {}),
            ...(Array.isArray(body?.images) && body.images.length ? { images: body.images } : {}),
            ...(Array.isArray(body?.references) && body.references.length ? { references: body.references } : {}),
          }),
        );
      }

      if (method === 'POST' && sub === 'cancel') {
        return sendJson(res, 200, await manager.cancelTurn(threadId));
      }
    }

    if (method === 'POST' && parts[1] === 'inputs' && parts[2] && parts.length === 3) {
      if (!manager.inputs.answer(parts[2], await readJson(req), true)) throw new HttpError(404, '问题已结束或已经回答');
      res.writeHead(204).end();
      return;
    }

    // POST /api/approvals/:id
    if (method === 'POST' && parts[1] === 'approvals' && parts[2]) {
      const body = await readJson(req);
      const decision: ApprovalDecision = body.cancel ? { cancelled: true } : { optionId: String(body.optionId ?? '') };
      if (!('cancelled' in decision) && !decision.optionId) throw new HttpError(400, 'optionId is required');
      if (!manager.resolveApproval(parts[2], decision)) throw new HttpError(404, 'approval not found or already resolved');
      res.writeHead(204).end();
      return;
    }

    sendJson(res, 404, { error: 'not found' });
  };

  const server = createServer((req, res) => {
    handle(req, res).catch((err) => sendError(res, err));
  });
  // Keep relay node HTTP connections warm across typical Workbench poll intervals.
  if (hosts && !trusted) {
    server.keepAliveTimeout = 60_000;
    server.headersTimeout = Math.max(server.headersTimeout, 65_000);
  }
  // Two kinds of upgrade: machines connecting out to this hub, and the desktop's VNC stream, here
  // or on another machine through the hub.
  if (desktop || (hosts && !trusted)) {
    server.on('upgrade', (req: IncomingMessage, socket, head: Buffer) => {
      socket.on('error', () => socket.destroy());
      if (hosts && !trusted && hosts.relay.upgrade(req, socket, head)) return;
      if (!desktop) return refuse(socket, 404, 'not found');
      const url = new URL(req.url ?? '/', 'http://localhost');
      const remote = /^\/api\/hosts\/([^/]+)\/proxy\/desktop\/vnc$/.exec(url.pathname);
      if (url.pathname !== '/api/desktop/vnc' && !remote) return refuse(socket, 404, 'not found');
      if (!trusted && !desktop.checkTicket(token, url.pathname, url.searchParams.get('exp'), url.searchParams.get('n'), url.searchParams.get('sig'))) {
        return refuse(socket, 403, 'this desktop link has expired; open the desktop again');
      }
      if (remote) {
        if (!hosts?.upgrade(decodeURIComponent(remote[1]), '/api/desktop/vnc', req, socket, head)) refuse(socket, 502, 'this machine is not connected');
        return;
      }
      desktop.accept(req, socket, head).catch(() => socket.destroy());
    });
  }
  return server;
}

/**
 * List directory contents, with validation against allowed workdirs.
 * Returns { path, files: [{name, type, size?, modified?}], parent? }
 */
function listDirectory(allowedWorkdirs: string[], dirPath: string) {
  const path = resolveAndValidate(allowedWorkdirs, dirPath);
  if (!existsSync(path) || !statSync(path).isDirectory()) {
    throw new HttpError(404, 'directory not found');
  }

  const entries = readdirSync(path, { withFileTypes: true });
  const files = entries.map((e) => {
    const stat = statSync(join(path, e.name));
    return {
      name: e.name,
      type: e.isDirectory() ? ('dir' as const) : ('file' as const),
      size: stat.size,
      modified: stat.mtime.toISOString(),
    };
  });

  const parent = path === normalize(allowedWorkdirs[0]) ? null : normalize(join(path, '..'));
  return { path, files, parent };
}

/**
 * Recursively build directory tree structure.
 * Returns { name, path, type: 'dir', children?: [] }
 */
function buildDirectoryTree(
  allowedWorkdirs: string[],
  rootPath: string,
  maxDepth: number,
  currentDepth = 0,
): any {
  const path = resolveAndValidate(allowedWorkdirs, rootPath);
  const stat = statSync(path);
  const name = path.split(sep).pop() || path;

  if (!stat.isDirectory()) {
    throw new HttpError(400, 'root must be a directory');
  }

  const node: any = { name, path, type: 'dir' };
  if (currentDepth >= maxDepth) return node;

  try {
    const entries = readdirSync(path, { withFileTypes: true });
    node.children = entries
      // Directories only, without hidden ones and dependency folders: nobody starts a thread in those,
      // and they can hold thousands of entries.
      .filter((e) => e.isDirectory() && !e.name.startsWith('.') && e.name !== 'node_modules')
      .map((e) => buildDirectoryTree(allowedWorkdirs, join(path, e.name), maxDepth, currentDepth + 1))
      .sort((a, b) => a.name.localeCompare(b.name));
    if (node.children.length === 0) delete node.children;
  } catch {
    // Permission denied or other errors: skip children
  }

  return node;
}

/**
 * Resolve a path and validate it's within allowed workdirs.
 * Prevents directory traversal attacks.
 */
function resolveAndValidate(allowedWorkdirs: string[], inputPath: string): string {
  const path = resolve(inputPath);
  if (!isWithinWorkdirs(path, allowedWorkdirs)) throw new HttpError(403, 'path is not in allowed workdirs');
  return path;
}

/**
 * Whether a live listener answers on this unix socket. That is how a running hub is told apart
 * from a leftover socket file, and how a second daemon is kept from starting beside the first.
 */
export function socketHeld(path: string): Promise<boolean> {
  if (!existsSync(path)) return Promise.resolve(false);
  return new Promise<boolean>((done) => {
    const probe = connect(path);
    probe.on('connect', () => {
      probe.destroy();
      done(true);
    });
    probe.on('error', () => done(false));
  });
}

/**
 * Listens on a unix socket that only this user can open, for the server whose requests need no
 * token. A socket another live daemon holds is left to it, and false is returned; one nobody
 * answers on is a leftover and is replaced.
 */
export async function listenPrivate(server: Server, path: string): Promise<boolean> {
  mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
  if (existsSync(path)) {
    const held = await socketHeld(path);
    if (held) return false;
    rmSync(path, { force: true });
  }
  // bind() happens inside listen(), so the mask is narrowed for that call alone: the socket is
  // never there with wider permissions, and nothing started meanwhile inherits the mask.
  const umask = process.umask(0o077);
  let listening: Promise<void>;
  try {
    listening = new Promise<void>((done, fail) => {
      server.once('error', fail);
      server.listen(path, () => {
        server.off('error', fail);
        done();
      });
    });
  } finally {
    process.umask(umask);
  }
  await listening;
  server.on('close', () => rmSync(path, { force: true }));
  return true;
}

function finishStream(req: IncomingMessage, res: ServerResponse, off: () => void): void {
  const ping = setInterval(() => res.write(': ping\n\n'), 15_000);
  const close = () => {
    clearInterval(ping);
    off();
    res.end();
  };
  req.on('close', close);
}
