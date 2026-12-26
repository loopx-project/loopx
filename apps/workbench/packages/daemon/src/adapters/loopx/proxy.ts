import { createHash, createHmac } from 'node:crypto';
import { closeSync, constants, fstatSync, openSync, readFileSync, realpathSync, statSync } from 'node:fs';
import { request as httpRequest, type IncomingMessage, type ServerResponse } from 'node:http';
import { homedir } from 'node:os';
import { basename, dirname, isAbsolute, join } from 'node:path';
import { isWithinWorkdirs } from '../../workdirs.js';

/**
 * `/api/loopx/<core path>` is forwarded to the LoopX core service (the Python chat server), which
 * keeps owning goals, todos, acceptance, the steward and the status projection. Workbench adds its own
 * auth in front and nothing else: the page talks to one origin, and the core stays on loopback.
 *
 * Only the core's own namespaces are forwarded (`/status.json`, `/healthz`, `/api/...`, and the
 * unified status-surface routes); anything else under `/api/loopx/` belongs to Workbench's own routes.
 */
export const CORE_URL_DEFAULT = 'http://127.0.0.1:8767';
const PREFIX = '/api/loopx';

const CORE_STATUS_ROUTES = new Set([
  '/periodic-report-workspace',
  '/periodic-report-workspace-projection',
  '/review-material',
  '/extension-presentation-surfaces',
  '/extension-projection',
  '/ssh-hosts',
]);
const CORE_STATUS_PREFIXES = ['/reward/', '/control-plane/configure-goal/'];

/** Status routes outside the Core API namespace. */
function isCoreStatusPath(path: string): boolean {
  if (!path.startsWith('/') || path.includes('..')) return false;
  return CORE_STATUS_ROUTES.has(path) || CORE_STATUS_PREFIXES.some((prefix) => path.startsWith(prefix));
}

/** The core path a workbench path maps to, or null when it is not a core route. */
export function corePath(path: string): string | null {
  if (!path.startsWith(`${PREFIX}/`)) return null;
  const rest = path.slice(PREFIX.length);
  if (rest.includes('..')) return null;
  if (rest === '/status.json' || rest === '/healthz' || rest.startsWith('/api/') || isCoreStatusPath(rest)) return rest;
  return null;
}

/** Hop-by-hop headers (RFC 9110 §7.6.1) describe one connection and never cross the proxy, either way. */
const HOP_BY_HOP = ['connection', 'keep-alive', 'proxy-connection', 'transfer-encoding', 'te', 'trailer', 'upgrade', 'proxy-authenticate', 'proxy-authorization'];
// The request body is re-sent with its own length, so the incoming framing (chunked or not) is dropped too.
const DROP_REQUEST = new Set([...HOP_BY_HOP, 'x-loopx-directory-read', 'x-loopx-local-owner', 'x-loopx-subagent-token', 'host', 'authorization', 'cookie', 'content-length', 'origin', 'referer']);
const DROP_RESPONSE = new Set(HOP_BY_HOP);

/** The headers that may be forwarded: none in `drop`, and none the sender named in its Connection header. */
function forwardable(headers: IncomingMessage['headers'], drop: Set<string>): Record<string, string | string[]> {
  const named = new Set(String(headers.connection ?? '').split(',').map((h) => h.trim().toLowerCase()).filter(Boolean));
  const out: Record<string, string | string[]> = {};
  for (const [k, v] of Object.entries(headers)) if (v !== undefined && !drop.has(k) && !named.has(k)) out[k] = v;
  return out;
}

export function coreUrl(env: NodeJS.ProcessEnv = process.env): URL {
  return new URL(env.LOOPX_WORKBENCH_LOOPX_CORE_URL || env.LOOCHAT_LOOPX_CORE_URL || CORE_URL_DEFAULT);
}

export function localCore(core: URL) {
  return core.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(core.hostname);
}

function proxiedWorkspaceRef(root: string): string {
  return `workspace-${createHash('sha256').update(root).digest('hex').slice(0, 12)}`;
}

/** The existing attached reader can also request a local, unrestricted second step. */
export function attachedHandoff(path: string) {
  return /^\/api\/loopx\/agent-handoff\/([^/]+)(\/managed-handoff)?$/.exec(path);
}

function isGoalResults(path: string | null): boolean {
  return path !== null && /^\/api\/chat\/goal-results(?:[;/]|$)/.test(path);
}

/** Normalize duplicate slashes, trailing slashes, and final path params consistently with Core dispatch. */
function normalizeSubagentRoute(path: string): string {
  return path.replace(/\/+/g, '/').replace(/\/+$/, '');
}

/** Match Core async subagent spawn route (`POST /api/chat/sessions/:id/subagents`). */
export function isAsyncSubagentSpawn(path: string | null, method?: string): boolean {
  if (path === null) return false;
  if (method !== undefined && method.toUpperCase() !== 'POST') return false;
  return /^\/api\/chat\/sessions\/[^/]+\/subagents(?:;[^/]*)?$/.test(normalizeSubagentRoute(path));
}

/** Match Core async subagent write routes (spawn and cancel), normalizing slashes and final path params. */
export function isAsyncSubagentMutation(path: string | null, method?: string): boolean {
  if (path === null) return false;
  if (method !== undefined && method.toUpperCase() !== 'POST') return false;
  return /^\/api\/chat\/sessions\/[^/]+\/subagents(?:\/[^/]+\/cancel)?(?:;[^/]*)?$/.test(normalizeSubagentRoute(path));
}

/** Core strips trailing slashes and final path parameters when dispatching session actions. */
export function requiresLocalOwner(path: string | null): boolean {
  return isGoalResults(path) || path !== null && /^\/api\/chat\/(?:sessions\/[^/]+\/managed-handoff|todo\/(?:handoff|returns))\/*(?:;[^/]*)?$/.test(path);
}

/** Match the same session upload routes and final parameters as Core. */
export function isStewardUploads(path: string | null): boolean {
  if (path === null) return false;
  // Core accepts trailing slashes on these routes; normalize them before the exact segment match.
  return /^\/api\/chat\/sessions\/[^/]+\/uploads(?:\/[^/]*)?(?:;[^/]*)?$/.test(path.replace(/\/+$/, ''));
}

/** Extract the parent session ID from a matched async subagent mutation route, or null if invalid. */
function asyncSubagentParentSessionId(path: string): string | null {
  const normalized = normalizeSubagentRoute(path);
  const match = /^\/api\/chat\/sessions\/([^/;]+)\/subagents(?:\/[^/;]+\/cancel)?(?:;[^/]*)?$/.exec(normalized);
  if (!match) return null;
  const raw = match[1];
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,159}$/.test(raw) || raw === '.' || raw === '..') return null;
  return raw;
}

const SUBAGENT_SECRET_FILENAME = '.async-subagent-secret';
const HEX_64_RE = /^[0-9a-f]{64}$/;

function b64urlEncode(data: Buffer): string {
  return data.toString('base64').replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
}

function nonEmptyString(value: string | undefined): string {
  return typeof value === 'string' ? value.trim() : '';
}

/** Resolve Core's runtime root consistently with Core and core.ts, never falling back when explicitly supplied. */
function resolveSubagentRuntimeRoot(options?: ProxyToCoreOptions): string {
  if (options?.runtimeRoot !== undefined) {
    return options.runtimeRoot.trim();
  }
  const envRoot =
    nonEmptyString(process.env.LOOPX_WORKBENCH_LOOPX_RUNTIME_ROOT)
    || nonEmptyString(process.env.LOOCHAT_LOOPX_RUNTIME_ROOT)
    || nonEmptyString(process.env.LOOPX_RUNTIME_ROOT);
  if (envRoot) return envRoot;
  const registry = nonEmptyString(options?.registryPath) || nonEmptyString(process.env.LOOPX_REGISTRY);
  if (registry && basename(registry) === 'registry.global.json') return dirname(registry);
  return join(homedir(), '.loopx');
}

/** Sign a short-lived owner capability token bound to one parent session using Core's 0600 runtime secret. */
function signOwnerSubagentToken(parentSessionId: string, options?: ProxyToCoreOptions): string | null {
  const runtimeRoot = resolveSubagentRuntimeRoot(options);
  if (!runtimeRoot) return null;
  const secretPath = join(runtimeRoot, 'chat', SUBAGENT_SECRET_FILENAME);
  let fd: number;
  try {
    fd = openSync(secretPath, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0));
  } catch {
    return null;
  }
  let rawHex: string;
  try {
    const st = fstatSync(fd);
    if (!st.isFile() || (st.mode & 0o077) !== 0) return null;
    rawHex = readFileSync(fd, 'ascii').trim().toLowerCase();
  } catch {
    return null;
  } finally {
    try { closeSync(fd); } catch { /* ignore close errors */ }
  }
  if (!HEX_64_RE.test(rawHex)) return null;
  const secret = Buffer.from(rawHex, 'hex');
  const now = Math.floor(Date.now() / 1000);
  const payload = { exp: now + 60, gid: null, iat: now, scope: 'owner', sid: parentSessionId, v: 1, ws: null };
  const payloadB64 = b64urlEncode(Buffer.from(JSON.stringify(payload), 'utf8'));
  const sigB64 = b64urlEncode(createHmac('sha256', secret).update(payloadB64, 'ascii').digest());
  return `${payloadB64}.${sigB64}`;
}

export interface ProxyToCoreOptions {
  /** Only a permanent login on this Workbench can grant unrestricted execution. */
  localOwner?: boolean;
  /** A permanent login or an operator link may use Steward attachments, but not managed handoff. */
  stewardOperator?: boolean;
  /** Authoritative Workbench workdirs enforced on proxied goal.create previews. */
  allowedWorkdirs?: readonly string[];
  /** Shared LoopX runtime root used to sign short-lived owner subagent capability tokens. */
  runtimeRoot?: string;
  /** Optional LoopX registry path used to derive the runtime root when unset. */
  registryPath?: string;
  onDirectory?: (payload: unknown) => void;
  onGoalTitle?: (goalId: string, title: string) => void;
  observeGoalTitles?: (res: ServerResponse) => (titles: Map<string, string>) => void;
}

interface ProxyRejection {
  status: number;
  error_code: string;
  error: string;
}

function validateWorkspacePath(rawWorkspace: unknown, allowedWorkdirs?: readonly string[]): ProxyRejection | null {
  if (rawWorkspace === undefined || rawWorkspace === null || rawWorkspace === '') return null;
  const roots = (allowedWorkdirs ?? []).filter((d): d is string => typeof d === 'string' && d.trim().length > 0);
  if (typeof rawWorkspace !== 'string' || !rawWorkspace.trim() || rawWorkspace.includes('\0') || !isAbsolute(rawWorkspace.trim())) {
    return { status: 400, error_code: 'invalid_workspace_path', error: 'workspace_path must be an existing absolute directory' };
  }
  let real: string;
  try {
    real = realpathSync(rawWorkspace.trim());
    if (!statSync(real).isDirectory()) throw new Error('not a directory');
  } catch {
    return { status: 400, error_code: 'invalid_workspace_path', error: 'workspace_path does not exist' };
  }
  if (!roots.length || !isWithinWorkdirs(real, roots)) {
    return { status: 403, error_code: 'workspace_not_allowed', error: 'workspace_path is not in the allowed workdirs' };
  }
  return null;
}

function validateProxiedAsyncSubagentSpawn(payload: Buffer, allowedWorkdirs?: readonly string[]): ProxyRejection | null {
  if (!payload.length) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(payload.toString('utf8'));
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
  const body = parsed as Record<string, unknown>;
  if (body.workspace_path === undefined || body.workspace_path === null || body.workspace_path === '') {
    return null;
  }
  return validateWorkspacePath(body.workspace_path, allowedWorkdirs);
}

function validateProxiedActionPreview(payload: Buffer, allowedWorkdirs?: readonly string[]): ProxyRejection | null {
  if (!payload.length) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(payload.toString('utf8'));
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
  const body = parsed as Record<string, unknown>;
  if (body.action_kind !== 'goal.create') return null;
  const rawParams = body.normalized_parameters;
  if (!rawParams || typeof rawParams !== 'object' || Array.isArray(rawParams)) return null;
  const params = rawParams as Record<string, unknown>;
  const roots = (allowedWorkdirs ?? []).filter((d): d is string => typeof d === 'string' && d.trim().length > 0);

  if (params.workspace_path !== undefined && params.workspace_path !== null) {
    const rejected = validateWorkspacePath(params.workspace_path, allowedWorkdirs);
    if (rejected) return rejected;
  }

  if (params.workspace_subpath !== undefined || params.workspace_root_ref !== undefined) {
    const rootRef = params.workspace_root_ref;
    const subpath = params.workspace_subpath;
    if (typeof rootRef !== 'string' || !rootRef.trim() || typeof subpath !== 'string' || !subpath.trim() || subpath.includes('\0') || subpath.includes('\\') || subpath.startsWith('/')) {
      return { status: 400, error_code: 'invalid_workspace_path', error: 'workspace_subpath must be a safe relative directory path' };
    }
    const parts = subpath.trim().split('/');
    if (parts.some((p) => p === '' || p === '.' || p === '..')) {
      return { status: 400, error_code: 'invalid_workspace_path', error: 'workspace_subpath must not contain traversal segments' };
    }
    let matchedRoot: string | null = null;
    for (const root of roots) {
      try {
        const realRoot = realpathSync(root);
        if (statSync(realRoot).isDirectory() && proxiedWorkspaceRef(realRoot) === rootRef) {
          matchedRoot = realRoot;
          break;
        }
      } catch { /* skip unreadable root */ }
    }
    if (!matchedRoot) {
      return { status: 403, error_code: 'workspace_not_allowed', error: 'workspace_root_ref is not in the allowed workdirs' };
    }
    let realTarget: string;
    try {
      realTarget = realpathSync(join(matchedRoot, ...parts));
      if (!statSync(realTarget).isDirectory()) throw new Error('not a directory');
    } catch {
      return { status: 400, error_code: 'invalid_workspace_path', error: 'workspace_subpath does not exist' };
    }
    if (!isWithinWorkdirs(realTarget, [matchedRoot])) {
      return { status: 403, error_code: 'workspace_not_allowed', error: 'workspace_subpath escapes the allowed workdirs' };
    }
  }

  return null;
}

/** Observe successful JSON responses only. Never buffer event streams or delay forwarding. */
function observeResponse(answer: IncomingMessage, { onGoalTitle, onDirectory }: ProxyToCoreOptions,
  notify?: (titles: Map<string, string>) => void) {
  const limit = 8 * 1024 * 1024;
  const encoding = answer.headers['content-encoding'];
  // A paired ledger has its own deadline. Release it as soon as we know
  // the raw bytes cannot be observed, without interrupting the browser stream.
  if (answer.statusCode !== 200 || Number(answer.headers['content-length']) > limit
    || (encoding && encoding.toLowerCase() !== 'identity')) {
    onDirectory?.(undefined);
    return;
  }
  const chunks: Buffer[] = [];
  let size = 0;
  function collect(chunk: Buffer) {
    size += chunk.length;
    if (size <= limit) chunks.push(chunk);
    else {
      answer.off('data', collect);
      chunks.length = 0;
      onDirectory?.(undefined);
    }
  }
  answer.on('data', collect);
  answer.on('end', () => {
    if (size > limit) return;
    try {
      // Match fetch().text() on the independent ledger path. Strip only
      // one leading UTF-8 BOM, leaving the browser's byte stream untouched.
      const text = Buffer.concat(chunks, size).toString('utf8');
      const body = JSON.parse(text.charCodeAt(0) === 0xfeff ? text.slice(1) : text);
      onDirectory?.(body);
      if (!notify) {
        const proposal = body.proposal;
        const receipt = proposal?.receipt;
        if (proposal?.action_kind === 'goal.update' && proposal.status === 'applied'
          && receipt?.projection_verified === true && ['goal_renamed', 'goal_title_unchanged'].includes(receipt.outcome)) {
          const ids = receipt.resource_ids;
          if (typeof ids?.goal_id === 'string' && typeof ids.title === 'string') onGoalTitle?.(ids.goal_id, ids.title);
        }
        return;
      }
      const titles = new Map<string, string>();
      const goals = body.run_history?.goals ?? body.goals;
      for (const goal of Array.isArray(goals) ? goals : []) {
        const id = goal?.id ?? goal?.goal_id;
        const title = goal?.display_name ?? goal?.title;
        if (goal?.registry_member !== false && typeof id === 'string' && typeof title === 'string' && title.trim()) titles.set(id, title);
      }
      if (titles.size) notify(titles);
    } catch { /* Cache refresh cannot change the Core response. */ }
  });
}

/** Streams the request to the core and the answer back, so event streams (SSE) keep flowing. */
export function proxyToCore(
  req: IncomingMessage,
  res: ServerResponse,
  path: string,
  search: string,
  core = coreUrl(),
  options?: ProxyToCoreOptions,
): Promise<void> {
  return new Promise<void>((resolve) => {
    const canUseStewardUploads = (options?.stewardOperator ?? options?.localOwner) === true;
    const taskReturns = path === '/api/chat/todo/returns';
    const invalidReturnRoute = path.startsWith('/api/chat/todo/returns') && (!taskReturns || !localCore(core));
    const report = isGoalResults(path);
    if (requiresLocalOwner(path) && (options?.localOwner !== true || invalidReturnRoute || (report && !localCore(core)))) {
      res.writeHead(403, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify({ ok: false, error: 'Owner access required', code: report ? 'owner_required' : 'handoff_owner' }));
      resolve();
      return;
    }
    const subagentMutation = isAsyncSubagentMutation(path, req.method);
    let subagentToken: string | null = null;
    if (subagentMutation) {
      if (options?.localOwner !== true || !localCore(core)) {
        res.writeHead(403, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
        res.end(JSON.stringify({ ok: false, error: 'Owner access required', code: 'owner_required' }));
        resolve();
        return;
      }
      const parentSid = asyncSubagentParentSessionId(path);
      if (!parentSid) {
        res.writeHead(400, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
        res.end(JSON.stringify({ ok: false, error: 'Invalid parent session id', code: 'invalid_id' }));
        resolve();
        return;
      }
      subagentToken = signOwnerSubagentToken(parentSid, options);
      if (!subagentToken) {
        res.writeHead(403, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
        res.end(JSON.stringify({ ok: false, error: 'Owner subagent capability unavailable', code: 'owner_required' }));
        resolve();
        return;
      }
    }
    const uploadRoute = isStewardUploads(path);
    if (uploadRoute && !canUseStewardUploads) {
      res.writeHead(403, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
      res.end(JSON.stringify({ ok: false, error: 'Owner access required', code: 'steward_upload_owner' }));
      resolve();
      return;
    }
    const attachmentRequest = uploadRoute ||
      (req.method === 'POST' && /^\/api\/chat\/sessions\/[^/]+\/turns\/*(?:;[^/]*)?$/.test(path));
    const uploadBodyLimit = 25 * 1024 * 1024;
    let uploadBodyBytes = 0;
    let uploadBodyRejected = false;
    const headers = forwardable(req.headers, DROP_REQUEST);
    if ((canUseStewardUploads && attachmentRequest) ||
        (options?.localOwner === true && (path === '/api/chat/todo/handoff' || taskReturns))) headers['x-loopx-local-owner'] = '1';
    if (subagentToken) headers['x-loopx-subagent-token'] = subagentToken;
    // Core needs an explicit length, including for raw file bytes sent chunked.
    const chunks: Buffer[] = [];
    req.on('data', (c: Buffer) => {
      if (uploadBodyRejected) return;
      uploadBodyBytes += c.length;
      if (uploadRoute && uploadBodyBytes > uploadBodyLimit) {
        uploadBodyRejected = true;
        chunks.length = 0;
        res.writeHead(413, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
        res.end(JSON.stringify({ ok: false, error: 'Upload exceeds the 25MB limit', error_code: 'steward_upload_too_large' }));
        resolve();
        return;
      }
      chunks.push(c);
    });
    req.on('error', () => { res.destroy(); resolve(); });
    req.on('end', () => { if (!uploadBodyRejected) send(Buffer.concat(chunks)); });
    const send = (payload: Buffer) => {
    if (path === '/api/actions/preview' && (req.method ?? 'GET').toUpperCase() === 'POST') {
      const rejected = validateProxiedActionPreview(payload, options?.allowedWorkdirs);
      if (rejected) {
        res.writeHead(rejected.status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(JSON.stringify({ ok: false, error: rejected.error, error_code: rejected.error_code }));
        resolve();
        return;
      }
    }
    if (isAsyncSubagentSpawn(path, req.method)) {
      const rejected = validateProxiedAsyncSubagentSpawn(payload, options?.allowedWorkdirs);
      if (rejected) {
        res.writeHead(rejected.status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
        res.end(JSON.stringify({ ok: false, error: rejected.error, error_code: rejected.error_code }));
        resolve();
        return;
      }
    }
    const titles = path === '/status.json' || path === '/api/chat/status' ? options?.observeGoalTitles?.(res) : undefined;
    const apply = options?.onGoalTitle && /^\/api\/actions\/[^/]+\/apply$/.test(path);
    const upstream = httpRequest(
      { hostname: core.hostname, port: core.port || 80, method: req.method, path: path + search,
        headers: { ...headers, host: core.host,
          ...(payload.length || (req.method !== 'GET' && req.method !== 'HEAD') ? { 'content-length': String(payload.length) } : {}) } },
      (answer) => {
        res.writeHead(answer.statusCode ?? 502, forwardable(answer.headers, DROP_RESPONSE));
        if (options && (titles || apply || options.onDirectory)) observeResponse(answer, options, titles);
        answer.pipe(res);
        answer.on('end', resolve);
        answer.on('error', () => { res.destroy(); resolve(); });
      },
    );
    upstream.on('error', (err) => {
      if (!res.headersSent) {
        res.writeHead(502, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: 'loopx_core_unavailable', message: `LoopX core is not reachable at ${core.origin}: ${err.message}` }));
      } else res.destroy();
      resolve();
    });
    // A page that goes away must not leave the core streaming to nobody.
    res.on('close', () => upstream.destroy());
    upstream.end(payload);
    };
  });
}
