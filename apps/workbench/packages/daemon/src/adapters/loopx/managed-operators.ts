import { HttpError } from '../../errors.js';
import type { ThreadManager } from '../../threads.js';
import { isWithinWorkdirs, type Workdirs } from '../../workdirs.js';
import type { LoopxBinding, LoopxBindings } from './binding.js';
import { CoreError } from './core.js';
import { localCore } from './managed-sessions.js';

export type AutoFoldMode = 'off' | 'interactive' | 'long_horizon_cache_safe';
export type ManagedOperatorPreset = 'off' | 'interactive' | 'long_horizon_bench' | 'custom';
export type ManagedOperatorLifecycleState = 'configured' | 'pending_next_turn' | 'effective';

export interface MetaDecisionOperatorsInput {
  stride?: boolean;
  stagnationSelectiveReset?: boolean;
  sessionRetrievalGated?: boolean;
  turnMemory?: boolean;
  ratchetGate?: boolean;
}

export interface ManagedOperatorPatchInput {
  preset?: ManagedOperatorPreset;
  autoFold?: AutoFoldMode;
  autoFoldThresholds?: Record<string, unknown> | null;
  metaDecisionOperators?: MetaDecisionOperatorsInput;
  strideParameters?: Record<string, unknown> | null;
  stagnationParameters?: Record<string, unknown> | null;
  reset?: boolean;
  inheritGoalDefault?: boolean;
  dryRun?: boolean;
}

export interface WorkbenchOperatorCapabilities {
  workspace_authorized: boolean;
  permission_mode: 'read_only' | 'workspace_write' | 'unrestricted_explicit';
  session_retrieval_provider_available: boolean;
  session_retrieval_unavailable_reason?: string;
  session_retrieval_authorized: boolean;
  session_retrieval_denial_reason?: string;
}

const VALID_ID_RE = /^[\w][\w.-]{0,159}$/;

function validateId(raw: string, label: string): string {
  const trimmed = typeof raw === 'string' ? raw.trim() : '';
  if (!trimmed || !VALID_ID_RE.test(trimmed) || ['.', '..'].includes(trimmed)) {
    throw new HttpError(400, `Invalid ${label}`);
  }
  return trimmed;
}

function validatePatchObject(input: unknown): Record<string, unknown> {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    throw new HttpError(400, 'Expected a JSON object body');
  }
  return input as Record<string, unknown>;
}

/**
 * Workbench Daemon adapter over Core's single TypeScript Managed Operator contract.
 * Re-verifies Workbench `workerSessionRetrieval` enablement, allowed workdirs, and
 * thread permission ceilings on every dispatch/readback without restarting the daemon.
 */
export class ManagedOperatorService {
  constructor(
    private readonly core: URL,
    private readonly bindings: LoopxBindings,
    private readonly dirs: Workdirs,
    private readonly getManager: () => ThreadManager | null,
    private readonly onGoalChanged: (goalId: string) => void,
  ) {}

  private requireLocalCore(): void {
    if (!localCore(this.core)) {
      throw new HttpError(409, 'Managed operators require a loopback Core endpoint', {
        code: 'managed_local_only',
      });
    }
  }

  private findBindingForSession(sessionId: string): LoopxBinding | undefined {
    for (const [, binding] of this.bindings.entries()) {
      if (binding.managedLaunch?.sessionId === sessionId || binding.handoff?.sessionId === sessionId) {
        return binding;
      }
    }
    return undefined;
  }

  /** Compute live per-request Workbench capabilities and authorization gates (never cached). */
  resolveDaemonCapabilities(sessionId: string): WorkbenchOperatorCapabilities {
    const manager = this.getManager();
    const retrievalEnabled = manager
      ? manager.references.isSessionRetrievalEnabled()
      : process.env.LOOPX_WORKBENCH_SESSION_RETRIEVAL === '1';

    const binding = this.findBindingForSession(sessionId);
    const allowedRoots = this.dirs.all();
    let workspaceAuthorized = true;
    let permissionMode: WorkbenchOperatorCapabilities['permission_mode'] = 'workspace_write';
    let retrievalAuthorized = true;
    let denialReason: string | undefined;

    if (binding) {
      if (binding.goalMissing) {
        workspaceAuthorized = false;
        retrievalAuthorized = false;
        denialReason = 'goal_binding_unavailable';
      } else if (allowedRoots.length > 0 && !isWithinWorkdirs(binding.workspace, allowedRoots)) {
        workspaceAuthorized = false;
        retrievalAuthorized = false;
        denialReason = 'workspace_outside_allowed_workdirs';
      }
      if (binding.permission === 'read_only') {
        permissionMode = 'read_only';
      } else if (binding.permission === 'full_access') {
        permissionMode = 'unrestricted_explicit';
      }
    }

    return {
      workspace_authorized: workspaceAuthorized,
      permission_mode: permissionMode,
      session_retrieval_provider_available: retrievalEnabled,
      ...(!retrievalEnabled
        ? { session_retrieval_unavailable_reason: 'workbench_session_retrieval_disabled' }
        : {}),
      session_retrieval_authorized: retrievalAuthorized,
      ...(denialReason ? { session_retrieval_denial_reason: denialReason } : {}),
    };
  }

  private mapCoreError(err: unknown): never {
    if (err instanceof HttpError) throw err;
    if (err instanceof CoreError) {
      throw new HttpError(err.status, err.message, {
        ...(err.code ? { code: err.code } : {}),
      });
    }
    throw new HttpError(502, err instanceof Error ? err.message : 'LoopX Core unavailable', {
      code: 'loopx_core_unavailable',
    });
  }

  private async requestCoreJson<T extends Record<string, unknown>>(
    path: string,
    init: {
      method?: string;
      body?: unknown;
      headers?: Record<string, string>;
      timeoutMs?: number;
    } = {},
  ): Promise<T> {
    this.requireLocalCore();
    const headers: Record<string, string> = {
      ...(init.headers ?? {}),
      ...(init.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    };
    let res: Response;
    try {
      res = await fetch(new URL(path, this.core), {
        method: init.method ?? (init.body === undefined ? 'GET' : 'POST'),
        redirect: 'error',
        headers: Object.keys(headers).length > 0 ? headers : undefined,
        body: init.body === undefined ? undefined : JSON.stringify(init.body),
        signal: AbortSignal.timeout(init.timeoutMs ?? 15_000),
      });
    } catch (err) {
      throw new CoreError(
        502,
        `LoopX Core unavailable (${this.core.origin}): ${err instanceof Error ? err.message : String(err)}`,
        'loopx_core_unavailable',
      );
    }
    let text: string;
    try {
      text = await res.text();
    } catch {
      if (!res.ok) throw new CoreError(res.status, `LoopX Core returned HTTP ${res.status}`);
      throw new CoreError(502, 'LoopX Core response interrupted', 'loopx_core_unavailable');
    }
    let parsed: Record<string, unknown> | null = null;
    try {
      parsed = text ? (JSON.parse(text) as Record<string, unknown>) : null;
    } catch {
      parsed = null;
    }
    if (!res.ok) {
      throw new CoreError(
        res.status,
        String(parsed?.error ?? parsed?.message ?? text.slice(0, 200) ?? res.status),
        typeof parsed?.error_code === 'string' ? parsed.error_code : undefined,
        parsed,
      );
    }
    return (parsed ?? {}) as T;
  }

  async readCatalog(): Promise<Record<string, unknown>> {
    try {
      return await this.requestCoreJson('/api/chat/goal-managed-operators?catalog_only=true', {
        timeoutMs: 10_000,
      });
    } catch (err) {
      this.mapCoreError(err);
    }
  }

  async readGoal(rawGoalId: string): Promise<Record<string, unknown>> {
    const goalId = validateId(rawGoalId, 'Goal id');
    try {
      const q = new URLSearchParams({ goal_id: goalId });
      return await this.requestCoreJson(`/api/chat/goal-managed-operators?${q}`, {
        timeoutMs: 10_000,
      });
    } catch (err) {
      this.mapCoreError(err);
    }
  }

  async configureGoal(rawGoalId: string, rawInput: unknown): Promise<Record<string, unknown>> {
    const goalId = validateId(rawGoalId, 'Goal id');
    const body = validatePatchObject(rawInput);
    if (body.goal_id !== undefined && body.goal_id !== goalId) {
      throw new HttpError(400, 'goal_id in body does not match route Goal id');
    }
    if (body.goalId !== undefined && body.goalId !== goalId) {
      throw new HttpError(400, 'goalId in body does not match route Goal id');
    }
    try {
      const result = await this.requestCoreJson('/api/chat/goal-managed-operators', {
        body: { ...body, goal_id: goalId },
        timeoutMs: 15_000,
      });
      if (result.applied === true) {
        this.onGoalChanged(goalId);
      }
      return result;
    } catch (err) {
      this.mapCoreError(err);
    }
  }

  async readSession(rawSessionId: string): Promise<Record<string, unknown>> {
    const sessionId = validateId(rawSessionId, 'session id');
    const caps = this.resolveDaemonCapabilities(sessionId);
    try {
      return await this.requestCoreJson(
        `/api/chat/sessions/${encodeURIComponent(sessionId)}/managed-operators`,
        {
          headers: { 'X-LoopX-Workbench-Operator-Capabilities': JSON.stringify(caps) },
          timeoutMs: 10_000,
        },
      );
    } catch (err) {
      this.mapCoreError(err);
    }
  }

  async configureSession(rawSessionId: string, rawInput: unknown): Promise<Record<string, unknown>> {
    const sessionId = validateId(rawSessionId, 'session id');
    const body = validatePatchObject(rawInput);
    const caps = this.resolveDaemonCapabilities(sessionId);
    try {
      const result = await this.requestCoreJson(
        `/api/chat/sessions/${encodeURIComponent(sessionId)}/managed-operators`,
        {
          body: { ...body, daemon_capabilities: caps },
          headers: { 'X-LoopX-Workbench-Operator-Capabilities': JSON.stringify(caps) },
          timeoutMs: 15_000,
        },
      );
      if (result.applied === true && typeof result.goal_id === 'string' && result.goal_id) {
        this.onGoalChanged(result.goal_id);
      }
      return result;
    } catch (err) {
      this.mapCoreError(err);
    }
  }

  async readLaunchFingerprint(rawSessionId: string): Promise<Record<string, unknown>> {
    const sessionId = validateId(rawSessionId, 'session id');
    const caps = this.resolveDaemonCapabilities(sessionId);
    try {
      return await this.requestCoreJson(
        `/api/chat/sessions/${encodeURIComponent(sessionId)}/launch-fingerprint`,
        {
          headers: { 'X-LoopX-Workbench-Operator-Capabilities': JSON.stringify(caps) },
          timeoutMs: 10_000,
        },
      );
    } catch (err) {
      this.mapCoreError(err);
    }
  }
}
