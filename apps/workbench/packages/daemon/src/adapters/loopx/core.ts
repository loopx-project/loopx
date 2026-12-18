import { createHash } from 'node:crypto';
import { execFile } from 'node:child_process';
import { existsSync, realpathSync, statSync } from 'node:fs';
import { homedir } from 'node:os';
import { basename, dirname, isAbsolute, join, resolve } from 'node:path';
import { realPath } from '../../workdirs.js';
import { compactGoalText } from './goal-title.js';
import { coreUrl } from './proxy.js';
import { canonicalLoopxSessionEnvironment } from './session-env.js';
import { cliSourceArgs, type LoopxCli } from './status.js';

/** The core refused or failed; `status` is the core's own, `code` its error_code when it gave one. */
export class CoreError extends Error {
  constructor(readonly status: number, message: string, readonly code?: string, readonly body?: unknown) { super(message); }
}

export async function coreJson<T = any>(path: string, init: { method?: string; body?: unknown; timeoutMs?: number; redirect?: RequestRedirect } = {}, core: URL = coreUrl()): Promise<T> {
  let res: Response;
  try {
    res = await fetch(new URL(path, core), {
      method: init.method ?? (init.body === undefined ? 'GET' : 'POST'),
      redirect: init.redirect,
      headers: init.body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
      signal: AbortSignal.timeout(init.timeoutMs ?? 60000),
    });
  } catch (err) {
    throw new CoreError(502, `LoopX 核心不可用（${core.origin}）：${err instanceof Error ? err.message : err}`, 'loopx_core_unavailable');
  }
  let text: string;
  try { text = await res.text(); }
  catch {
    // A lost response body leaves a successful write uncertain. Preserve
    // an explicit refusal so callers cannot recover through a conflict.
    if (!res.ok) throw new CoreError(res.status, `LoopX 核心返回 HTTP ${res.status}`);
    throw new CoreError(502, 'LoopX 核心响应中断', 'loopx_core_unavailable');
  }
  let body: any = null;
  try { body = text ? JSON.parse(text) : null; } catch { /* not JSON */ }
  if (!res.ok) throw new CoreError(res.status, String(body?.error ?? body?.message ?? text.slice(0, 200) ?? res.status), body?.error_code, body);
  return body as T;
}

/** The token the core's goal.create gives a server-configured workspace root: sha256 of the path, first 12 hex. */
export function workspaceRef(root: string): string {
  return `workspace-${createHash('sha256').update(root).digest('hex').slice(0, 12)}`;
}

export interface CoreProject { title: string; goal_workspace_ref?: string; grant?: string }

/**
 * The directories the core lets a Goal be created in, by their opaque creation reference and display title.
 * The core does not say their paths; a directory chosen here is matched by computing its reference.
 * Others need the core restarted with --scan-path.
 */
export async function grantedWorkspaces(core?: URL): Promise<{ ref: string; title: string }[]> {
  const res = await coreJson<{ projects: CoreProject[] }>('/api/chat/projects', {}, core);
  return res.projects.flatMap((p) => p.goal_workspace_ref ? [{ ref: p.goal_workspace_ref, title: p.title }] : []);
}

const CONTRACT_ERROR_DIAGNOSTIC_SCHEMA = 'loopx_contract_error_diagnostic_v0';

interface RegistryGoalRow {
  id?: string;
  repo?: string;
  status?: string;
  activation_state?: unknown;
}

/**
 * Extract Goals verified by Core's registry inspection while staying fail-closed on
 * load/envelope/digest errors, global diagnostics, or untyped failures. Only Goals
 * unaffected by typed goal-scoped diagnostics survive when `ok` is false.
 */
function verifiedRegisteredGoals(result: unknown): RegistryGoalRow[] {
  if (!result || typeof result !== 'object' || Array.isArray(result)) return [];
  const payload = result as Record<string, unknown>;
  if (payload.error || !Array.isArray(payload.goals)) return [];
  const goals = payload.goals.filter((g): g is RegistryGoalRow => !!g && typeof g === 'object' && !Array.isArray(g));
  if (payload.ok === true) return goals;
  if (payload.ok !== false) return [];

  const diagnostics = payload.problem_diagnostics;
  if (!Array.isArray(diagnostics) || diagnostics.length === 0) return [];
  if (!Array.isArray(payload.problems) || payload.problems.length !== diagnostics.length) return [];

  const affected = new Set<string>();
  for (const item of diagnostics) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) return [];
    const diag = item as Record<string, unknown>;
    if (diag.schema_version !== CONTRACT_ERROR_DIAGNOSTIC_SCHEMA) return [];
    if (diag.scope === 'goal') {
      const id = typeof diag.goal_id === 'string' ? diag.goal_id.trim() : '';
      if (!id) return [];
      affected.add(id);
    } else if (diag.scope === 'goals') {
      if (!Array.isArray(diag.goal_ids) || diag.goal_ids.length === 0) return [];
      for (const raw of diag.goal_ids) {
        const id = typeof raw === 'string' ? raw.trim() : '';
        if (!id) return [];
        affected.add(id);
      }
    } else {
      return [];
    }
  }
  return goals.filter((g) => typeof g.id === 'string' && g.id.trim().length > 0 && !affected.has(g.id.trim()));
}

/** Core's registry command owns decoding and validation, including strict envelopes and their digest. */
async function registeredGoals(cli: LoopxCli): Promise<RegistryGoalRow[]> {
  if (!cli.registry) return [];
  const [exe, ...prefix] = cli.command;
  const { stdout, code } = await new Promise<{ stdout: string; code: number }>((resolve, reject) => {
    execFile(exe, [...prefix, ...cliSourceArgs(cli), '--format', 'json', 'registry'], {
      cwd: cli.cwd, timeout: 20000, maxBuffer: 8 * 1024 * 1024, env: { ...process.env, LOOPX_USAGE_PING: '0' },
    }, (error, stdout) => {
      if (!error) return resolve({ stdout, code: 0 });
      if (typeof error.code === 'number' && !error.killed && !error.signal) {
        return resolve({ stdout, code: error.code });
      }
      reject(error);
    });
  });
  if (code !== 0 && code !== 1) return [];
  const result = JSON.parse(stdout);
  if (code === 1 && result?.ok !== false) return [];
  return verifiedRegisteredGoals(result);
}

export async function registeredGoalWorkspace(goalId: string, cli: LoopxCli) {
  const matches = (await registeredGoals(cli)).filter(g => g.id === goalId);
  if (matches.length !== 1) return null;
  const { repo, activation_state } = matches[0]!;
  return typeof repo === 'string' && repo ? { root: repo, activation: activation_state } : null;
}

export async function registeredGoalRoot(goalId: string, cli: LoopxCli): Promise<string | null> {
  return (await registeredGoalWorkspace(goalId, cli))?.root ?? null;
}

export interface JoinCoreBindingResult {
  status: 'recorded' | 'agent_not_registered' | 'unavailable';
  hostSurface: 'workbench';
  threadId: string;
  agentId: string;
  reason?: string;
}

/** The part of a confirmed Core binding a conversation keeps. */
export function laneOf(result: JoinCoreBindingResult): Omit<JoinCoreBindingResult, 'hostSurface' | 'threadId'> {
  const { status, agentId, reason } = result;
  return { status, agentId, ...(reason ? { reason } : {}) };
}

/** Canonical identity for a registry used by persisted Core-scoped state. */
export function coreRegistryIdentity(cli: Pick<LoopxCli, 'registry' | 'cwd'>): string {
  const registry = cli.registry ?? '';
  if (!registry) return '';
  const absolute = isAbsolute(registry) ? registry : resolve(cli.cwd ?? process.cwd(), registry);
  try { return realpathSync(absolute); }
  catch { return resolve(absolute); }
}

function sameRegistryPath(left: string, leftCwd: string | undefined, right: string, rightCwd: string | undefined): boolean {
  // The shim resolves a relative registry after its own `cd`; without the
  // corresponding base we cannot prove that both sides name the same Core.
  if ((!isAbsolute(left) && !leftCwd) || (!isAbsolute(right) && !rightCwd)) return false;
  return coreRegistryIdentity({ registry: left, cwd: leftCwd })
    === coreRegistryIdentity({ registry: right, cwd: rightCwd });
}

/** Whether `loopx` on a hosted session's PATH reaches the same Core registry as the service. */
export function sessionCoreCli(
  cli: LoopxCli, env: NodeJS.ProcessEnv = process.env, daemonCwd: string = process.cwd(),
): boolean {
  const session = canonicalLoopxSessionEnvironment(env, daemonCwd);
  const command = session.LOOPX_WORKBENCH_LOOPX_CMD?.trim() ?? '';
  const registry = session.LOOPX_WORKBENCH_LOOPX_REGISTRY;
  // The shim refuses a bare `loopx` because it would select itself and then falls
  // through to another install on PATH. Do not advertise Core-only commands in that case.
  if (!command || command.split(/\s+/, 1)[0] === 'loopx' || !registry || !cli.registry) return false;
  const cliCwd = cli.cwd ? (isAbsolute(cli.cwd) ? cli.cwd : resolve(daemonCwd, cli.cwd)) : undefined;
  return sameRegistryPath(registry, session.LOOPX_WORKBENCH_LOOPX_CWD, cli.registry, cliCwd);
}

/** Only Core can verify the binding in both registries. A failed bind leaves the local chat usable. */
export async function recordWorkbenchThreadBinding(
  cli: LoopxCli, goalId: string, threadId: string, agentId: string,
): Promise<JoinCoreBindingResult> {
  const identity = { hostSurface: 'workbench' as const, threadId, agentId };
  const { registry } = cli;
  if (!registry) return { ...identity, status: 'unavailable', reason: 'registry_unconfigured' };
  const [exe, ...prefix] = cli.command;
  const runtimeRoot = cli.runtimeRoot ?? (basename(registry) === 'registry.global.json' ? dirname(registry) : undefined);
  const args = [
    ...prefix, ...cliSourceArgs({ ...cli, registry, ...(runtimeRoot ? { runtimeRoot } : {}) }), '--format', 'json', 'bind-agent-thread',
    '--goal-id', goalId, '--thread-id', threadId, '--host-surface', identity.hostSurface, '--agent-id', agentId, '--execute',
  ];
  try {
    // The CLI also writes a JSON refusal to stdout on exit 1.
    const { stdout, failed } = await new Promise<{ stdout: string; failed: boolean }>(resolve => {
      execFile(exe, args, {
        cwd: cli.cwd, timeout: 15_000, maxBuffer: 1024 * 1024, env: { ...process.env, LOOPX_USAGE_PING: '0' },
      }, (error, stdout) => resolve({ stdout, failed: !!error }));
    });
    const payload = JSON.parse(stdout);
    const binding = payload?.binding;
    if (!failed && payload?.ok === true && binding?.status === 'bound' && binding.host_surface === identity.hostSurface
      && binding.thread_id === threadId && binding.agent_id === agentId
      && payload.registration_readback?.verified === true && payload.global_sync?.ok !== false) {
      return { ...identity, status: 'recorded' };
    }
    const reason = payload?.error_kind;
    if (reason === 'agent_not_registered') return { ...identity, status: reason, reason };
    return { ...identity, status: 'unavailable', reason: typeof reason === 'string' && reason ? reason : 'bind_failed' };
  } catch {
    return { ...identity, status: 'unavailable', reason: 'bind_failed' };
  }
}

function* directoryAndParents(path: string): Generator<string> {
  for (let dir = path; ; dir = dirname(dir)) {
    yield dir;
    if (dirname(dir) === dir) return;
  }
}

export interface WorkbenchCandidates {
  checkout: string;
  registered: string[];
  candidates: string[];
}

export async function workbenchCandidates(cli: LoopxCli, checkout: string, candidates: string[]): Promise<WorkbenchCandidates> {
  const goals = await registeredGoals(cli).catch(() => []);
  const registered = goals.flatMap(g => g?.status === 'active' && typeof g.repo === 'string' ? [g.repo] : []);
  return { checkout, registered: [...new Set(registered)], candidates: [...new Set(candidates)] };
}

/** Candidate paths are local. The Core owns their current grants. */
export function currentWorkbenchRoots(discovery: WorkbenchCandidates, core = coreUrl()): () => Promise<string[]> {
  const { checkout, candidates } = discovery;
  const registered = new Set(discovery.registered);
  let checkoutFallback = true;
  return async () => {
    if (!['127.0.0.1', 'localhost', '[::1]'].includes(core.hostname) || core.protocol !== 'http:') return [];
    const response = await coreJson<{ projects: CoreProject[] }>('/api/chat/projects', { timeoutMs: 1800, redirect: 'error' }, core).catch(() => null);
    if (!Array.isArray(response?.projects)) return [];
    const grants = new Map(response.projects.filter(p => typeof p?.goal_workspace_ref === 'string').map(p => [p.goal_workspace_ref, p.grant]));
    // Once Core has governed the checkout, removing its grant must not restore the developer fallback.
    for (const dir of directoryAndParents(realPath(checkout))) {
      if (grants.has(workspaceRef(dir))) checkoutFallback = false;
    }
    return matchWorkbenchRoots(checkout, candidates, registered, grants, checkoutFallback);
  };
}

/** Managed standalone checkouts created by install.sh / `loopx upgrade` carry an installed-revision
 *  marker inside `.git/` and must never be offered as a fallback user project workspace. */
function isManagedWorkbenchCheckout(dir: string): boolean {
  return (
    existsSync(join(dir, '.git', 'loopx-workbench-installed-revision')) ||
    existsSync(join(dir, '.git', 'loochat-installed-revision'))
  );
}

function matchWorkbenchRoots(checkout: string, candidates: string[], registered: Set<string>,
  grants: Map<string | undefined, string | undefined>, checkoutFallback: boolean): string[] {
  const result = new Set<string>();
  const restrictedAncestors = new Set<string>();
  const homeAndParents = new Set(directoryAndParents(realPath(homedir())));
  for (const path of [checkout, ...registered, ...candidates]) {
    if (!path || !isAbsolute(path) || path.includes(',') || path.trim() !== path) continue;
    try {
      const real = realpathSync(path);
      // The root, home, and ancestors of home are never an inferred project.
      if (!statSync(real).isDirectory() || homeAndParents.has(real) || real.includes(',')) continue;
      // A grant names its whole workspace. Match canonical ancestors locally; only return the
      // concrete registered project, never the inferred parent or an arbitrary launch directory.
      let writable = false;
      let restricted = false;
      for (const dir of directoryAndParents(real)) {
        if (homeAndParents.has(dir)) break;
        const ref = workspaceRef(dir);
        if (!grants.has(ref)) continue;
        if (grants.get(ref) !== 'workspace_write') {
          // Returning any ancestor would put this known restricted subtree back in scope.
          for (const parent of directoryAndParents(dir)) restrictedAncestors.add(parent);
          restricted = true;
          break;
        }
        if (dir === real || registered.has(path)) writable = true;
      }
      if (
        !restricted &&
        (writable || (checkoutFallback && path === checkout && existsSync(join(real, '.git')) && !isManagedWorkbenchCheckout(real)))
      ) result.add(real);
    } catch { /* A removed or inaccessible local candidate is not an available workspace. */ }
  }
  return [...result].filter(dir => !restrictedAncestors.has(dir));
}

export interface GoalDraft {
  goalId: string;
  title: string;
  objective: string;
  completion: string;
  boundary: string;
  goalAgentId: string;
  managedAgentId?: string;
  workspaceRef: string;
  /** Verified absolute directory inside LOOPX_WORKBENCH_WORKDIRS, passed when the Core has not pre-granted it via --scan-path. */
  workspacePath?: string;
  /** In the core's words (see corePermission). */
  permission: string;
  operationId: string;
  /** The words the Goal's own fields are written in (the first task, the labels in the objective). Defaults to Chinese, as the core's first users read it. */
  locale?: 'zh' | 'en';
}

/** `zh` for a Chinese Accept-Language, English for anything else. */
export const goalLocale = (acceptLanguage: unknown): 'zh' | 'en' => (typeof acceptLanguage === 'string' && /^\s*zh/i.test(acceptLanguage) ? 'zh' : 'en');

const WORDS = {
  zh: { create: (title: string) => `创建 Goal：${title}`, completion: '完成条件', boundary: '执行边界', advanceUntil: (c: string) => `推进目标直到满足：${c}`, advance: (o: string) => `推进目标：${o}` },
  en: { create: (title: string) => `Create Goal: ${title}`, completion: 'Completion', boundary: 'Boundary', advanceUntil: (c: string) => `Advance the goal until it is met: ${c}`, advance: (o: string) => `Advance the goal: ${o}` },
} as const;

const CORE_GOAL_TITLE_MAX = 200;
const CORE_GOAL_SUMMARY_MAX = 200;
const CORE_GOAL_TEXT_MAX = 1000;
const CORE_GOAL_INITIAL_TODO_MAX = 400;

// An ordinary Workbench launch can deliver a longer first message. Core Turn works from the Goal itself.
export const managedLaunchLimits = {
  maxLength: CORE_GOAL_TEXT_MAX,
  // A separator, a localized field label, and a colon with spacing.
  detailOverhead: Math.max(...Object.values(WORDS).flatMap(w => [w.completion.length, w.boundary.length])) + 3,
};

export function fitsManagedObjective(objective: string, ...details: string[]) {
  const { maxLength, detailOverhead } = managedLaunchLimits;
  return details.reduce((n, field) => n + (field ? field.length + detailOverhead : 0), objective.length) <= maxLength;
}

const LINE_BREAK_OR_SPACE_CTRL = /[\t\n\v\f\r\u0085\u2028\u2029]+/g;
const NON_VISIBLE_CTRL = /[\u0000-\u001F\u007F-\u009F]/g;
const LONE_SURROGATE = /(?:[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF])/g;

/**
 * Normalizes arbitrary user text into single-line visible text safe for LoopX Core metadata:
 * strips lone UTF-16 surrogates and non-visible control characters, collapses whitespace, and
 * truncates at a Unicode code-point boundary so both UTF-16 and Python code-point lengths stay <= maxLen.
 */
export function boundedVisibleText(value: string, maxLen: number): string {
  if (maxLen <= 0 || typeof value !== 'string') return '';
  const cleaned = value
    .replace(LONE_SURROGATE, '')
    .replace(LINE_BREAK_OR_SPACE_CTRL, ' ')
    .replace(NON_VISIBLE_CTRL, '')
    .replace(/\s+/g, ' ')
    .trim();
  if (!cleaned || cleaned.length <= maxLen) return cleaned;
  if (maxLen === 1) {
    for (const ch of cleaned) return ch.length <= 1 ? ch : '…';
    return '…';
  }
  const limit = maxLen - 1;
  let out = '';
  let len = 0;
  for (const ch of cleaned) {
    if (len + ch.length > limit) break;
    out += ch;
    len += ch.length;
  }
  return `${out.trimEnd()}…`;
}

export function defaultGoalTitle(objective: string, now = new Date()): string {
  const cleaned = compactGoalText(boundedVisibleText(objective, objective.length));
  const date = /^((?:\d{4}-)?\d{2}-\d{2})\s*\|\s*/.exec(cleaned);
  const prefix = date?.[1] ?? [now.getMonth() + 1, now.getDate()].map(n => String(n).padStart(2, '0')).join('-');
  return boundedVisibleText(`${prefix} | ${cleaned.slice(date?.[0].length ?? 0)}`, 80);
}

/** The goal.create review request, shaped as the dashboard shapes it, plus open_session:false (workbench opens the thread). */
export function goalCreateRequest(d: GoalDraft) {
  const words = WORDS[d.locale ?? 'zh'], sep = d.locale === 'en' ? ': ' : '：';
  const title = boundedVisibleText(d.title, CORE_GOAL_TITLE_MAX);
  const objective = boundedVisibleText(d.objective, CORE_GOAL_TEXT_MAX);
  const completion = boundedVisibleText(d.completion, CORE_GOAL_TEXT_MAX);
  const boundary = boundedVisibleText(d.boundary, CORE_GOAL_TEXT_MAX);
  const combinedObjective = boundedVisibleText(
    [objective, completion ? `${words.completion}${sep}${completion}` : '', boundary ? `${words.boundary}${sep}${boundary}` : ''].filter(Boolean).join(' '),
    CORE_GOAL_TEXT_MAX,
  );
  const initialTodo = boundedVisibleText(
    completion ? words.advanceUntil(completion) : words.advance(objective),
    CORE_GOAL_INITIAL_TODO_MAX,
  );
  return {
    action_kind: 'goal.create',
    context: { kind: 'manager', goal_id: null },
    idempotency_key: `workbench-goal.create-${d.operationId}`,
    summary: boundedVisibleText(words.create(title), CORE_GOAL_SUMMARY_MAX),
    normalized_parameters: {
      goal_id: d.goalId,
      title,
      objective: combinedObjective,
      ...(completion ? { completion_criteria: completion } : {}),
      ...(boundary ? { execution_boundary: boundary } : {}),
      initial_todos: [initialTodo],
      agent_id: d.goalAgentId,
      ...(d.managedAgentId && { managed_agent_id: d.managedAgentId }),
      permission: d.permission,
      workspace_ref: d.workspaceRef,
      ...(d.workspacePath ? { workspace_path: d.workspacePath } : {}),
      heartbeat: { enabled: false, cadence: '1d', timezone: 'Asia/Shanghai' },
      stop_condition: 'goal_complete',
      open_session: false,
    },
  };
}

export const previewGoalCreate = (d: GoalDraft, core?: URL) => coreJson<{ proposal: any }>('/api/actions/preview', { body: goalCreateRequest(d) }, core);
export const loadProposal = (id: string, core?: URL) => coreJson<{ proposal: any }>(`/api/actions/${encodeURIComponent(id)}`, {}, core);
export const applyProposal = (id: string, core?: URL) => coreJson<{ proposal: any; turn: unknown }>(`/api/actions/${encodeURIComponent(id)}/apply`, { body: {} }, core);
