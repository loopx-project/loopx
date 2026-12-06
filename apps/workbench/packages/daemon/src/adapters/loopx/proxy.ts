import { createHash } from 'node:crypto';
import { realpathSync, statSync } from 'node:fs';
import { request as httpRequest, type IncomingMessage, type ServerResponse } from 'node:http';
import { isAbsolute, join } from 'node:path';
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

const STATUS_ONLY_EXACT = new Set([
  '/periodic-report-workspace',
  '/periodic-report-workspace-projection',
  '/review-material',
  '/extension-presentation-surfaces',
  '/extension-projection',
  '/ssh-hosts',
]);
const STATUS_ONLY_PREFIXES = ['/reward/', '/control-plane/configure-goal/'];

/** Whether a core path belongs to the status-surface endpoints (routable to LOOPX_WORKBENCH_LOOPX_STATUS_URL when set). */
export function isStatusOnlyPath(path: string): boolean {
  if (!path.startsWith('/') || path.includes('..')) return false;
  return STATUS_ONLY_EXACT.has(path) || STATUS_ONLY_PREFIXES.some((prefix) => path.startsWith(prefix));
}

/** The core path a workbench path maps to, or null when it is not a core route. */
export function corePath(path: string): string | null {
  if (!path.startsWith(`${PREFIX}/`)) return null;
  const rest = path.slice(PREFIX.length);
  if (rest.includes('..')) return null;
  if (rest === '/status.json' || rest === '/healthz' || rest.startsWith('/api/') || isStatusOnlyPath(rest)) return rest;
  return null;
}

/** Hop-by-hop headers (RFC 9110 §7.6.1) describe one connection and never cross the proxy, either way. */
const HOP_BY_HOP = ['connection', 'keep-alive', 'proxy-connection', 'transfer-encoding', 'te', 'trailer', 'upgrade', 'proxy-authenticate', 'proxy-authorization'];
// The request body is re-sent with its own length, so the incoming framing (chunked or not) is dropped too.
const DROP_REQUEST = new Set([...HOP_BY_HOP, 'host', 'authorization', 'cookie', 'content-length', 'origin', 'referer']);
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

/** Target upstream URL for a mapped core path; uses LOOPX_WORKBENCH_LOOPX_STATUS_URL for status-only routes when configured. */
export function targetUrlForCorePath(path: string, env: NodeJS.ProcessEnv = process.env): URL {
  const statusUrl = env.LOOPX_WORKBENCH_LOOPX_STATUS_URL || env.LOOCHAT_LOOPX_STATUS_URL;
  if (isStatusOnlyPath(path) && statusUrl) return new URL(statusUrl);
  return coreUrl(env);
}

function proxiedWorkspaceRef(root: string): string {
  return `workspace-${createHash('sha256').update(root).digest('hex').slice(0, 12)}`;
}

export interface ProxyToCoreOptions {
  /** Authoritative Workbench workdirs enforced on proxied goal.create previews. */
  allowedWorkdirs?: readonly string[];
}

interface ProxyRejection {
  status: number;
  error_code: string;
  error: string;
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
    if (typeof params.workspace_path !== 'string' || !params.workspace_path.trim() || params.workspace_path.includes('\0') || !isAbsolute(params.workspace_path.trim())) {
      return { status: 400, error_code: 'invalid_workspace_path', error: 'workspace_path must be an existing absolute directory' };
    }
    let real: string;
    try {
      real = realpathSync(params.workspace_path.trim());
      if (!statSync(real).isDirectory()) throw new Error('not a directory');
    } catch {
      return { status: 400, error_code: 'invalid_workspace_path', error: 'workspace_path does not exist' };
    }
    if (!roots.length || !isWithinWorkdirs(real, roots)) {
      return { status: 403, error_code: 'workspace_not_allowed', error: 'workspace_path is not in the allowed workdirs' };
    }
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

/** Streams the request to the core and the answer back, so event streams (SSE) keep flowing. */
export function proxyToCore(
  req: IncomingMessage,
  res: ServerResponse,
  path: string,
  search: string,
  core = targetUrlForCorePath(path),
  options?: ProxyToCoreOptions,
): Promise<void> {
  return new Promise<void>((resolve) => {
    const headers = forwardable(req.headers, DROP_REQUEST);
    // The core is Python's http.server, which does not read a chunked request body. The body is buffered
    // (these are small JSON requests) and sent with its length; only the answer is streamed.
    const chunks: Buffer[] = [];
    req.on('data', (c: Buffer) => chunks.push(c));
    req.on('error', () => { res.destroy(); resolve(); });
    req.on('end', () => send(Buffer.concat(chunks)));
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
    const upstream = httpRequest(
      { hostname: core.hostname, port: core.port || 80, method: req.method, path: path + search,
        headers: { ...headers, host: core.host, ...(payload.length || (req.method !== 'GET' && req.method !== 'HEAD') ? { 'content-length': String(payload.length) } : {}) } },
      (answer) => {
        res.writeHead(answer.statusCode ?? 502, forwardable(answer.headers, DROP_RESPONSE));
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
