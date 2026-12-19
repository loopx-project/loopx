/**
 * Workbench Web client and pure readback projections for Goal & Managed Session
 * Auto Fold and Meta-Decision Operator configuration and Launch Fingerprints.
 *
 * Semantic vocabulary owner reuse: mirrors the canonical TypeScript contract
 * `loopx_managed_operator_config_v0`, `loopx_managed_operator_readback_v0`, and
 * `loopx_managed_launch_fingerprint_v0` owned by
 * `loopx/control_plane/turn_driver/managed_operator_config.ts` and exposed via
 * Workbench Daemon `/api/loopx/goals/:goalId/managed-operators` and
 * `/api/loopx/managed-sessions/:sessionId/{operators,launch-fingerprint}`.
 */

import { t } from '../i18n';
import { getLoopxHostId, loopxApiPath } from './host-url';

export const AUTO_FOLD_MODES = ['off', 'interactive', 'long_horizon_cache_safe'] as const;
export type AutoFoldMode = (typeof AUTO_FOLD_MODES)[number];

export const MANAGED_OPERATOR_PRESET_CHOICES = ['interactive', 'long_horizon_bench', 'off'] as const;
export type ManagedOperatorPresetChoice = (typeof MANAGED_OPERATOR_PRESET_CHOICES)[number];
export type ManagedOperatorPreset = ManagedOperatorPresetChoice | 'custom';

export const META_DECISION_OPERATOR_KEYS = [
  'stride',
  'stagnationSelectiveReset',
  'sessionRetrievalGated',
  'turnMemory',
  'ratchetGate',
] as const;
export type MetaDecisionOperatorKey = (typeof META_DECISION_OPERATOR_KEYS)[number];

export type ManagedOperatorLifecycleState = 'configured' | 'pending_next_turn' | 'effective';
export type OperatorEffectiveStatus = 'off' | 'effective' | 'capability_unavailable' | 'permission_denied';
export type ManagedOperatorSource = 'default' | 'goal_policy' | 'session_override';
export type PendingNextTurnReason = 'active_turn_in_flight' | 'awaiting_next_turn_dispatch';

export interface AutoFoldThresholds {
  highWatermarkRatio: number;
  highWatermarkTokens: number | null;
  minNetSavingsTokens: number;
  coldPrefillAmortizationTokens: number;
  minNetSavingsBytes: number;
  quiescentBoundary: boolean;
  replaceExploratoryContext: boolean;
  tokenizerEncoding: string;
}

export interface MetaDecisionOperatorsConfig {
  stride: boolean;
  stagnationSelectiveReset: boolean;
  sessionRetrievalGated: boolean;
  turnMemory: boolean;
  ratchetGate: boolean;
}

export interface ManagedOperatorConfigured {
  preset: ManagedOperatorPreset;
  autoFold: AutoFoldMode;
  autoFoldThresholds: AutoFoldThresholds | null;
  metaDecisionOperators: MetaDecisionOperatorsConfig;
  source: ManagedOperatorSource;
  active: boolean;
  configuredFingerprint: string;
}

export interface AutoFoldRuntimeState {
  configuredMode: AutoFoldMode;
  effectiveMode: AutoFoldMode;
  active: boolean;
  status: OperatorEffectiveStatus;
  reason: string | null;
  foldMode: string | null;
  thresholds: AutoFoldThresholds | null;
}

export interface MetaOperatorRuntimeState {
  configured: boolean;
  active: boolean;
  status: OperatorEffectiveStatus;
  reason: string | null;
}

export interface DegradedOperatorItem {
  operator: 'autoFold' | MetaDecisionOperatorKey;
  status: 'capability_unavailable' | 'permission_denied';
  reason: string | null;
}

export interface ManagedOperatorEvaluationBlock {
  autoFold: AutoFoldRuntimeState;
  metaDecisionOperators: Record<MetaDecisionOperatorKey, MetaOperatorRuntimeState>;
  degradedOperators: DegradedOperatorItem[];
}

export interface ManagedOperatorEffectiveSnapshot extends ManagedOperatorEvaluationBlock {
  adopted: boolean;
  adoptedTurnId: string | null;
  adoptedTurnInstanceId: string | null;
  adoptedAt: string | null;
  configuredFingerprint: string;
  effectiveFingerprint: string;
  launchFingerprint: string | null;
  roleLaunchFingerprint: string | null;
}

export interface ManagedOperatorPendingNextTurn {
  reason: PendingNextTurnReason;
  activeTurnId: string | null;
  targetConfiguredFingerprint: string;
  targetEffectiveFingerprintPreview: string | null;
  preflightEffective: ManagedOperatorEvaluationBlock;
}

export interface ManagedLaunchFingerprintSummary {
  state: ManagedOperatorLifecycleState;
  launchFingerprint: string;
  configuredFingerprint: string;
  effectiveFingerprint: string;
  pendingConfiguredFingerprint: string | null;
  roleLaunchFingerprint: string | null;
  adoptedTurnId: string | null;
  adoptedTurnInstanceId: string | null;
  executor: Record<string, unknown>;
}

export interface GoalManagedOperatorsReadback {
  goalId: string;
  goalInstanceId: string | null;
  state: 'configured';
  explicitlyConfigured: boolean;
  configured: ManagedOperatorConfigured;
  configuredFingerprint: string;
}

export interface SessionManagedOperatorsReadback {
  sessionId: string;
  goalId: string;
  managedAgentId: string;
  goalInstanceId: string | null;
  activeTurnId: string | null;
  state: ManagedOperatorLifecycleState;
  configured: ManagedOperatorConfigured;
  pendingNextTurn: ManagedOperatorPendingNextTurn | null;
  effective: ManagedOperatorEffectiveSnapshot;
  launchFingerprint: ManagedLaunchFingerprintSummary;
}

export interface SessionLaunchFingerprintReadback extends ManagedLaunchFingerprintSummary {
  sessionId: string;
  goalId: string;
  managedAgentId: string;
  goalInstanceId: string | null;
  activeTurnId: string | null;
  configured: ManagedOperatorConfigured;
  pendingNextTurn: ManagedOperatorPendingNextTurn | null;
  effective: ManagedOperatorEffectiveSnapshot;
}

export type GoalManagedOperatorPatch =
  | { reset: true }
  | {
      preset?: ManagedOperatorPresetChoice;
      autoFold?: AutoFoldMode;
      metaDecisionOperators?: Partial<MetaDecisionOperatorsConfig>;
    };

export type SessionManagedOperatorPatch =
  | { inheritGoalDefault: true }
  | {
      preset?: ManagedOperatorPresetChoice;
      autoFold?: AutoFoldMode;
      metaDecisionOperators?: Partial<MetaDecisionOperatorsConfig>;
    };

export interface SessionIdentityTarget {
  sessionId: string;
  goalId: string;
  agentId: string;
  instance?: string | null;
}

export type ManagedOperatorsErrorKind = 'unavailable' | 'identity_mismatch' | 'request_failed';

export class ManagedOperatorsError extends Error {
  readonly kind: ManagedOperatorsErrorKind;
  readonly status?: number;
  readonly code?: string;

  constructor(
    kind: ManagedOperatorsErrorKind,
    message: string,
    options?: { status?: number; code?: string },
  ) {
    super(message);
    this.name = 'ManagedOperatorsError';
    this.kind = kind;
    this.status = options?.status;
    this.code = options?.code;
  }
}

const DEFAULT_THRESHOLDS_BY_MODE: Record<Exclude<AutoFoldMode, 'off'>, AutoFoldThresholds> = {
  interactive: {
    highWatermarkRatio: 0.85,
    highWatermarkTokens: null,
    minNetSavingsTokens: 1024,
    coldPrefillAmortizationTokens: 0,
    minNetSavingsBytes: 4096,
    quiescentBoundary: true,
    replaceExploratoryContext: true,
    tokenizerEncoding: 'o200k_base',
  },
  long_horizon_cache_safe: {
    highWatermarkRatio: 0.75,
    highWatermarkTokens: null,
    minNetSavingsTokens: 4096,
    coldPrefillAmortizationTokens: 8192,
    minNetSavingsBytes: 16384,
    quiescentBoundary: true,
    replaceExploratoryContext: true,
    tokenizerEncoding: 'o200k_base',
  },
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asAutoFoldMode(value: unknown): AutoFoldMode {
  return value === 'interactive' || value === 'long_horizon_cache_safe' ? value : 'off';
}

function asPreset(value: unknown): ManagedOperatorPreset {
  if (value === 'off' || value === 'interactive' || value === 'long_horizon_bench' || value === 'custom') {
    return value;
  }
  return 'off';
}

function asLifecycleState(value: unknown): ManagedOperatorLifecycleState {
  if (value === 'pending_next_turn' || value === 'effective') return value;
  return 'configured';
}

function asOperatorStatus(value: unknown): OperatorEffectiveStatus {
  if (value === 'effective' || value === 'capability_unavailable' || value === 'permission_denied') {
    return value;
  }
  return 'off';
}

function asSource(value: unknown): ManagedOperatorSource {
  if (value === 'goal_policy' || value === 'session_override') return value;
  return 'default';
}

function parseThresholds(raw: unknown, fallbackMode: AutoFoldMode): AutoFoldThresholds | null {
  if (fallbackMode === 'off' && !raw) return null;
  const obj = asRecord(raw);
  const defaults = fallbackMode === 'off' ? null : DEFAULT_THRESHOLDS_BY_MODE[fallbackMode];
  if (!obj) return defaults;
  return {
    highWatermarkRatio:
      typeof obj.highWatermarkRatio === 'number' && Number.isFinite(obj.highWatermarkRatio)
        ? obj.highWatermarkRatio
        : (defaults?.highWatermarkRatio ?? 0.75),
    highWatermarkTokens:
      typeof obj.highWatermarkTokens === 'number' && Number.isFinite(obj.highWatermarkTokens)
        ? obj.highWatermarkTokens
        : null,
    minNetSavingsTokens:
      typeof obj.minNetSavingsTokens === 'number' && Number.isFinite(obj.minNetSavingsTokens)
        ? obj.minNetSavingsTokens
        : (defaults?.minNetSavingsTokens ?? 4096),
    coldPrefillAmortizationTokens:
      typeof obj.coldPrefillAmortizationTokens === 'number' && Number.isFinite(obj.coldPrefillAmortizationTokens)
        ? obj.coldPrefillAmortizationTokens
        : (defaults?.coldPrefillAmortizationTokens ?? 0),
    minNetSavingsBytes:
      typeof obj.minNetSavingsBytes === 'number' && Number.isFinite(obj.minNetSavingsBytes)
        ? obj.minNetSavingsBytes
        : (defaults?.minNetSavingsBytes ?? 4096),
    quiescentBoundary: obj.quiescentBoundary !== false,
    replaceExploratoryContext: obj.replaceExploratoryContext !== false,
    tokenizerEncoding: typeof obj.tokenizerEncoding === 'string' ? obj.tokenizerEncoding : 'o200k_base',
  };
}

export function parseManagedOperatorConfigured(raw: unknown, fallbackFp = ''): ManagedOperatorConfigured {
  const obj = asRecord(raw) ?? {};
  const autoFold = asAutoFoldMode(obj.autoFold);
  const opsObj = asRecord(obj.metaDecisionOperators) ?? {};
  const metaDecisionOperators: MetaDecisionOperatorsConfig = {
    stride: opsObj.stride === true,
    stagnationSelectiveReset: opsObj.stagnationSelectiveReset === true,
    sessionRetrievalGated: opsObj.sessionRetrievalGated === true,
    turnMemory: opsObj.turnMemory === true,
    ratchetGate: opsObj.ratchetGate === true,
  };
  const anyActive =
    autoFold !== 'off' || META_DECISION_OPERATOR_KEYS.some((key) => metaDecisionOperators[key]);
  const fp =
    typeof obj.configured_fingerprint === 'string' && obj.configured_fingerprint.trim()
      ? obj.configured_fingerprint.trim()
      : fallbackFp;
  return {
    preset: asPreset(obj.preset),
    autoFold,
    autoFoldThresholds: parseThresholds(obj.autoFoldThresholds, autoFold),
    metaDecisionOperators,
    source: asSource(obj.source),
    active: typeof obj.active === 'boolean' ? obj.active : anyActive,
    configuredFingerprint: fp,
  };
}

function isOperatorKey(value: string): value is 'autoFold' | MetaDecisionOperatorKey {
  return value === 'autoFold' || (META_DECISION_OPERATOR_KEYS as readonly string[]).includes(value);
}

function parseEvaluationBlock(raw: unknown): ManagedOperatorEvaluationBlock {
  const obj = asRecord(raw) ?? {};
  const autoFoldRaw = asRecord(obj.autoFold) ?? {};
  const configuredMode = asAutoFoldMode(autoFoldRaw.configuredMode);
  const effectiveMode = asAutoFoldMode(autoFoldRaw.effectiveMode);
  const autoFoldStatus = asOperatorStatus(autoFoldRaw.status);
  const autoFold: AutoFoldRuntimeState = {
    configuredMode,
    effectiveMode,
    active: autoFoldRaw.active === true && autoFoldStatus === 'effective' && effectiveMode !== 'off',
    status: autoFoldStatus,
    reason: typeof autoFoldRaw.reason === 'string' && autoFoldRaw.reason.trim() ? autoFoldRaw.reason.trim() : null,
    foldMode: typeof autoFoldRaw.foldMode === 'string' ? autoFoldRaw.foldMode : null,
    thresholds: parseThresholds(autoFoldRaw.thresholds, effectiveMode !== 'off' ? effectiveMode : configuredMode),
  };

  const opsRaw = asRecord(obj.metaDecisionOperators) ?? {};
  const metaDecisionOperators = {} as Record<MetaDecisionOperatorKey, MetaOperatorRuntimeState>;
  for (const key of META_DECISION_OPERATOR_KEYS) {
    const entry = asRecord(opsRaw[key]) ?? {};
    const status = asOperatorStatus(entry.status);
    metaDecisionOperators[key] = {
      configured: entry.configured === true,
      active: entry.active === true && status === 'effective',
      status,
      reason: typeof entry.reason === 'string' && entry.reason.trim() ? entry.reason.trim() : null,
    };
  }

  const degradedMap = new Map<'autoFold' | MetaDecisionOperatorKey, DegradedOperatorItem>();
  const rawDegraded = Array.isArray(obj.degraded_operators)
    ? obj.degraded_operators
    : Array.isArray(obj.degradedOperators)
      ? obj.degradedOperators
      : [];
  for (const item of rawDegraded) {
    const row = asRecord(item);
    if (!row || typeof row.operator !== 'string' || !isOperatorKey(row.operator)) continue;
    if (row.status !== 'capability_unavailable' && row.status !== 'permission_denied') continue;
    degradedMap.set(row.operator, {
      operator: row.operator,
      status: row.status,
      reason: typeof row.reason === 'string' && row.reason.trim() ? row.reason.trim() : null,
    });
  }
  if (
    (autoFold.status === 'capability_unavailable' || autoFold.status === 'permission_denied') &&
    !degradedMap.has('autoFold')
  ) {
    degradedMap.set('autoFold', {
      operator: 'autoFold',
      status: autoFold.status,
      reason: autoFold.reason,
    });
  }
  for (const key of META_DECISION_OPERATOR_KEYS) {
    const state = metaDecisionOperators[key];
    if (
      (state.status === 'capability_unavailable' || state.status === 'permission_denied') &&
      !degradedMap.has(key)
    ) {
      degradedMap.set(key, {
        operator: key,
        status: state.status,
        reason: state.reason,
      });
    }
  }

  return {
    autoFold,
    metaDecisionOperators,
    degradedOperators: [...degradedMap.values()],
  };
}

function parseEffectiveSnapshot(raw: unknown): ManagedOperatorEffectiveSnapshot {
  const obj = asRecord(raw) ?? {};
  const evalBlock = parseEvaluationBlock(obj);
  return {
    ...evalBlock,
    adopted: obj.adopted === true,
    adoptedTurnId: typeof obj.adopted_turn_id === 'string' && obj.adopted_turn_id.trim() ? obj.adopted_turn_id.trim() : null,
    adoptedTurnInstanceId:
      typeof obj.adopted_turn_instance_id === 'string' && obj.adopted_turn_instance_id.trim()
        ? obj.adopted_turn_instance_id.trim()
        : null,
    adoptedAt: typeof obj.adopted_at === 'string' && obj.adopted_at.trim() ? obj.adopted_at.trim() : null,
    configuredFingerprint: typeof obj.configured_fingerprint === 'string' ? obj.configured_fingerprint : '',
    effectiveFingerprint: typeof obj.effective_fingerprint === 'string' ? obj.effective_fingerprint : '',
    launchFingerprint:
      typeof obj.launch_fingerprint === 'string' && obj.launch_fingerprint.trim() ? obj.launch_fingerprint.trim() : null,
    roleLaunchFingerprint:
      typeof obj.role_launch_fingerprint === 'string' && obj.role_launch_fingerprint.trim()
        ? obj.role_launch_fingerprint.trim()
        : null,
  };
}

function parsePendingNextTurn(raw: unknown): ManagedOperatorPendingNextTurn | null {
  const obj = asRecord(raw);
  if (!obj) return null;
  const reason: PendingNextTurnReason =
    obj.reason === 'active_turn_in_flight' ? 'active_turn_in_flight' : 'awaiting_next_turn_dispatch';
  return {
    reason,
    activeTurnId: typeof obj.active_turn_id === 'string' && obj.active_turn_id.trim() ? obj.active_turn_id.trim() : null,
    targetConfiguredFingerprint:
      typeof obj.target_configured_fingerprint === 'string' ? obj.target_configured_fingerprint : '',
    targetEffectiveFingerprintPreview:
      typeof obj.target_effective_fingerprint_preview === 'string' && obj.target_effective_fingerprint_preview.trim()
        ? obj.target_effective_fingerprint_preview.trim()
        : null,
    preflightEffective: parseEvaluationBlock(obj.preflight_effective),
  };
}

function parseLaunchFingerprintSummary(
  raw: unknown,
  fallbackState: ManagedOperatorLifecycleState,
  configuredFp: string,
  effectiveFp: string,
): ManagedLaunchFingerprintSummary {
  const obj = asRecord(raw) ?? {};
  return {
    state: obj.state ? asLifecycleState(obj.state) : fallbackState,
    launchFingerprint: typeof obj.launch_fingerprint === 'string' ? obj.launch_fingerprint : '',
    configuredFingerprint:
      typeof obj.configured_fingerprint === 'string' && obj.configured_fingerprint
        ? obj.configured_fingerprint
        : configuredFp,
    effectiveFingerprint:
      typeof obj.effective_fingerprint === 'string' && obj.effective_fingerprint
        ? obj.effective_fingerprint
        : effectiveFp,
    pendingConfiguredFingerprint:
      typeof obj.pending_configured_fingerprint === 'string' && obj.pending_configured_fingerprint.trim()
        ? obj.pending_configured_fingerprint.trim()
        : null,
    roleLaunchFingerprint:
      typeof obj.role_launch_fingerprint === 'string' && obj.role_launch_fingerprint.trim()
        ? obj.role_launch_fingerprint.trim()
        : null,
    adoptedTurnId: typeof obj.adopted_turn_id === 'string' && obj.adopted_turn_id.trim() ? obj.adopted_turn_id.trim() : null,
    adoptedTurnInstanceId:
      typeof obj.adopted_turn_instance_id === 'string' && obj.adopted_turn_instance_id.trim()
        ? obj.adopted_turn_instance_id.trim()
        : null,
    executor: asRecord(obj.executor) ?? {},
  };
}

export function parseGoalManagedOperatorsReadback(
  raw: unknown,
  expectedGoalId: string,
): GoalManagedOperatorsReadback {
  const obj = asRecord(raw);
  if (!obj || obj.ok === false) {
    throw new ManagedOperatorsError('unavailable', 'Goal managed operator readback unavailable');
  }
  if (typeof obj.goal_id === 'string' && obj.goal_id !== expectedGoalId) {
    throw new ManagedOperatorsError('identity_mismatch', 'Goal identity mismatch on operator readback');
  }
  const topFp = typeof obj.configured_fingerprint === 'string' ? obj.configured_fingerprint : '';
  const configured = parseManagedOperatorConfigured(obj.configured, topFp);
  return {
    goalId: expectedGoalId,
    goalInstanceId:
      typeof obj.goal_instance_id === 'string' && obj.goal_instance_id.trim() ? obj.goal_instance_id.trim() : null,
    state: 'configured',
    explicitlyConfigured: obj.explicitly_configured === true || configured.source === 'goal_policy',
    configured,
    configuredFingerprint: configured.configuredFingerprint || topFp,
  };
}

function verifySessionIdentity(obj: Record<string, unknown>, target: SessionIdentityTarget): void {
  if (typeof obj.session_id === 'string' && obj.session_id !== target.sessionId) {
    throw new ManagedOperatorsError('identity_mismatch', 'Managed session identity mismatch');
  }
  if (typeof obj.goal_id === 'string' && obj.goal_id !== target.goalId) {
    throw new ManagedOperatorsError('identity_mismatch', 'Managed session goal mismatch');
  }
  if (typeof obj.managed_agent_id === 'string' && obj.managed_agent_id !== target.agentId) {
    throw new ManagedOperatorsError('identity_mismatch', 'Managed session agent mismatch');
  }
  if (
    target.instance &&
    typeof obj.goal_instance_id === 'string' &&
    obj.goal_instance_id !== target.instance
  ) {
    throw new ManagedOperatorsError('identity_mismatch', 'Managed session goal lifetime mismatch');
  }
}

export function parseSessionManagedOperatorsReadback(
  raw: unknown,
  target: SessionIdentityTarget,
): SessionManagedOperatorsReadback {
  const obj = asRecord(raw);
  if (!obj || obj.ok === false) {
    throw new ManagedOperatorsError('unavailable', 'Session managed operator readback unavailable');
  }
  verifySessionIdentity(obj, target);
  const state = asLifecycleState(obj.state);
  const configured = parseManagedOperatorConfigured(obj.configured);
  const effective = parseEffectiveSnapshot(obj.effective);
  const pendingNextTurn = state === 'pending_next_turn' ? parsePendingNextTurn(obj.pending_next_turn) : null;
  const launchFingerprint = parseLaunchFingerprintSummary(
    obj.launch_fingerprint,
    state,
    configured.configuredFingerprint,
    effective.effectiveFingerprint,
  );
  return {
    sessionId: target.sessionId,
    goalId: target.goalId,
    managedAgentId: target.agentId,
    goalInstanceId:
      typeof obj.goal_instance_id === 'string' && obj.goal_instance_id.trim()
        ? obj.goal_instance_id.trim()
        : (target.instance ?? null),
    activeTurnId: typeof obj.active_turn_id === 'string' && obj.active_turn_id.trim() ? obj.active_turn_id.trim() : null,
    state,
    configured,
    pendingNextTurn,
    effective,
    launchFingerprint,
  };
}

export function parseSessionLaunchFingerprintReadback(
  raw: unknown,
  target: SessionIdentityTarget,
): SessionLaunchFingerprintReadback {
  const obj = asRecord(raw);
  if (!obj || obj.ok === false) {
    throw new ManagedOperatorsError('unavailable', 'Session launch fingerprint unavailable');
  }
  verifySessionIdentity(obj, target);
  const state = asLifecycleState(obj.state);
  const configured = parseManagedOperatorConfigured(obj.configured);
  const effective = parseEffectiveSnapshot(obj.effective);
  const pendingNextTurn = state === 'pending_next_turn' ? parsePendingNextTurn(obj.pending_next_turn) : null;
  const summary = parseLaunchFingerprintSummary(
    obj,
    state,
    configured.configuredFingerprint,
    effective.effectiveFingerprint,
  );
  return {
    ...summary,
    sessionId: target.sessionId,
    goalId: target.goalId,
    managedAgentId: target.agentId,
    goalInstanceId:
      typeof obj.goal_instance_id === 'string' && obj.goal_instance_id.trim()
        ? obj.goal_instance_id.trim()
        : (target.instance ?? null),
    activeTurnId: typeof obj.active_turn_id === 'string' && obj.active_turn_id.trim() ? obj.active_turn_id.trim() : null,
    configured,
    pendingNextTurn,
    effective,
  };
}

async function requestOperatorEndpoint(
  path: string,
  token: string | undefined,
  options: { method?: 'GET' | 'POST'; body?: Record<string, unknown>; signal?: AbortSignal } = {},
): Promise<unknown> {
  const hostBefore = getLoopxHostId();
  if (hostBefore) {
    throw new ManagedOperatorsError('unavailable', 'Managed operators require a local daemon', {
      status: 409,
      code: 'managed_local_only',
    });
  }
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (options.body !== undefined) headers['Content-Type'] = 'application/json';

  let res: Response;
  try {
    res = await fetch(loopxApiPath(path, hostBefore), {
      method: options.method ?? (options.body !== undefined ? 'POST' : 'GET'),
      headers: Object.keys(headers).length > 0 ? headers : undefined,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: options.signal,
    });
  } catch (cause) {
    options.signal?.throwIfAborted();
    throw new ManagedOperatorsError(
      'unavailable',
      cause instanceof Error ? cause.message : 'Network error',
    );
  }
  options.signal?.throwIfAborted();
  if (getLoopxHostId() !== hostBefore) {
    throw new ManagedOperatorsError('identity_mismatch', 'Active host changed during operator request');
  }

  let parsed: Record<string, unknown> | null = null;
  try {
    parsed = asRecord(await res.json());
  } catch {
    parsed = null;
  }

  if (!res.ok) {
    const code = typeof parsed?.code === 'string'
      ? parsed.code
      : typeof parsed?.error_code === 'string'
        ? parsed.error_code
        : undefined;
    const message =
      (typeof parsed?.error === 'string' && parsed.error.trim()) ||
      (typeof parsed?.message === 'string' && parsed.message.trim()) ||
      `HTTP ${res.status}`;
    const isUnavailable =
      res.status === 404 ||
      res.status === 501 ||
      (res.status === 409 && code === 'managed_local_only') ||
      ((res.status === 502 || res.status === 503) && (!options.method || options.method === 'GET'));
    throw new ManagedOperatorsError(isUnavailable ? 'unavailable' : 'request_failed', message, {
      status: res.status,
      code,
    });
  }

  return parsed;
}

export async function readGoalManagedOperators(
  token: string | undefined,
  goalId: string,
  signal?: AbortSignal,
): Promise<GoalManagedOperatorsReadback> {
  const payload = await requestOperatorEndpoint(
    `/api/loopx/goals/${encodeURIComponent(goalId)}/managed-operators`,
    token,
    { method: 'GET', signal },
  );
  return parseGoalManagedOperatorsReadback(payload, goalId);
}

export async function configureGoalManagedOperators(
  token: string | undefined,
  goalId: string,
  patch: GoalManagedOperatorPatch,
  signal?: AbortSignal,
): Promise<GoalManagedOperatorsReadback> {
  const body: Record<string, unknown> = 'reset' in patch ? { reset: true } : { ...patch };
  const payload = await requestOperatorEndpoint(
    `/api/loopx/goals/${encodeURIComponent(goalId)}/managed-operators`,
    token,
    { method: 'POST', body, signal },
  );
  return parseGoalManagedOperatorsReadback(payload, goalId);
}

export async function readSessionManagedOperators(
  target: SessionIdentityTarget,
  token: string | undefined,
  signal?: AbortSignal,
): Promise<SessionManagedOperatorsReadback> {
  const payload = await requestOperatorEndpoint(
    `/api/loopx/managed-sessions/${encodeURIComponent(target.sessionId)}/operators`,
    token,
    { method: 'GET', signal },
  );
  return parseSessionManagedOperatorsReadback(payload, target);
}

export async function configureSessionManagedOperators(
  target: SessionIdentityTarget,
  token: string | undefined,
  patch: SessionManagedOperatorPatch,
  signal?: AbortSignal,
): Promise<SessionManagedOperatorsReadback> {
  const body: Record<string, unknown> =
    'inheritGoalDefault' in patch ? { inheritGoalDefault: true } : { ...patch };
  const payload = await requestOperatorEndpoint(
    `/api/loopx/managed-sessions/${encodeURIComponent(target.sessionId)}/operators`,
    token,
    { method: 'POST', body, signal },
  );
  return parseSessionManagedOperatorsReadback(payload, target);
}

export async function readSessionLaunchFingerprint(
  target: SessionIdentityTarget,
  token: string | undefined,
  signal?: AbortSignal,
): Promise<SessionLaunchFingerprintReadback> {
  const payload = await requestOperatorEndpoint(
    `/api/loopx/managed-sessions/${encodeURIComponent(target.sessionId)}/launch-fingerprint`,
    token,
    { method: 'GET', signal },
  );
  return parseSessionLaunchFingerprintReadback(payload, target);
}

// ---------------------------------------------------------------- Pure UI Formatting & Badge Projections

export function shortFingerprint(fp: string | null | undefined, length = 12): string {
  const trimmed = typeof fp === 'string' ? fp.trim() : '';
  if (!trimmed) return '—';
  return trimmed.length <= length ? trimmed : trimmed.slice(0, length);
}

export function formatTokenCompact(tokens: number | null | undefined): string {
  if (typeof tokens !== 'number' || !Number.isFinite(tokens) || tokens <= 0) return '0';
  if (tokens >= 1024 && tokens % 1024 === 0) return `${tokens / 1024}k`;
  if (tokens >= 1000 && tokens % 1000 === 0) return `${tokens / 1000}k`;
  if (tokens >= 1024) return `${(tokens / 1024).toFixed(1).replace(/\.0$/, '')}k`;
  return String(Math.round(tokens));
}

export function formatAutoFoldBadgeText(
  mode: AutoFoldMode,
  thresholds?: AutoFoldThresholds | null,
): string | null {
  if (mode === 'off') return null;
  const resolved = thresholds ?? DEFAULT_THRESHOLDS_BY_MODE[mode];
  const thresholdTag = `≥${formatTokenCompact(resolved.minNetSavingsTokens)}`;
  return mode === 'long_horizon_cache_safe'
    ? `Auto Fold: Cache-Safe ${thresholdTag}`
    : `Auto Fold: Interactive ${thresholdTag}`;
}

export function formatAutoFoldThresholdSummary(
  mode: AutoFoldMode,
  thresholds?: AutoFoldThresholds | null,
): string {
  if (mode === 'off') return t('loopx.operators.autoFoldSummaryOff');
  const resolved = thresholds ?? DEFAULT_THRESHOLDS_BY_MODE[mode];
  const pct = Math.round(resolved.highWatermarkRatio * 100);
  return t(
    'loopx.operators.autoFoldSummary',
    pct,
    formatTokenCompact(resolved.minNetSavingsTokens),
    formatTokenCompact(resolved.coldPrefillAmortizationTokens),
  );
}

export function formatOperatorSourceLabel(source: ManagedOperatorSource): string {
  if (source === 'session_override') return t('loopx.operators.sourceSession');
  if (source === 'goal_policy') return t('loopx.operators.sourceGoal');
  return t('loopx.operators.sourceDefault');
}

export function formatPresetLabel(preset: ManagedOperatorPreset): string {
  if (preset === 'long_horizon_bench') return t('loopx.operators.presetBench');
  if (preset === 'interactive') return t('loopx.operators.presetInteractive');
  if (preset === 'custom') return t('loopx.operators.presetCustom');
  return t('loopx.operators.presetOff');
}

export function formatMetaOperatorChipLabel(key: MetaDecisionOperatorKey): string {
  return t(`loopx.operators.chip.${key}`);
}

export function formatMetaOperatorTitle(key: MetaDecisionOperatorKey): string {
  return t(`loopx.operators.op.${key}`);
}

export function formatMetaOperatorHint(key: MetaDecisionOperatorKey): string {
  return t(`loopx.operators.op.${key}Hint`);
}

export function formatDegradedOperatorReason(
  reason: string | null | undefined,
  status: 'capability_unavailable' | 'permission_denied',
): string {
  switch (reason) {
    case 'turn_memory_consent_required':
      return t('loopx.operators.reason.turnMemoryConsent');
    case 'turn_memory_provider_unavailable':
    case 'turn_memory_provider_not_installed':
      return t('loopx.operators.reason.turnMemoryProvider');
    case 'workbench_session_retrieval_disabled':
    case 'session_retrieval_provider_unavailable':
      return t('loopx.operators.reason.retrievalDisabled');
    case 'session_retrieval_unauthorized':
      return t('loopx.operators.reason.retrievalUnauthorized');
    case 'read_only_session_ratchet_denied':
      return t('loopx.operators.reason.ratchetReadOnly');
    case 'git_workspace_unavailable':
      return t('loopx.operators.reason.ratchetGitUnavailable');
    case 'checkpoint_ratchet_workflow_unavailable':
      return t('loopx.operators.reason.ratchetWorkflowUnavailable');
    case 'workspace_outside_allowed_workdirs':
    case 'session_scope_unauthorized':
      return t('loopx.operators.reason.workspaceOutside');
    case 'goal_instance_mismatch':
    case 'goal_binding_unavailable':
      return t('loopx.operators.reason.goalInstanceMismatch');
    default:
      return status === 'permission_denied'
        ? t('loopx.operators.reason.genericDenied')
        : t('loopx.operators.reason.genericUnavailable');
  }
}

export interface ActiveOperatorsBadgeSummary {
  lifecycleState: ManagedOperatorLifecycleState;
  stateLabel: string;
  pendingReason: PendingNextTurnReason | null;
  activeAutoFoldText: string | null;
  activeOperatorKeys: MetaDecisionOperatorKey[];
  activeOperatorChips: string[];
  activeCount: number;
  pendingTargetText: string | null;
  degraded: DegradedOperatorItem[];
  source: ManagedOperatorSource;
}

function summarizeTargetPreview(
  configured: ManagedOperatorConfigured,
  preflight?: ManagedOperatorEvaluationBlock | null,
): string {
  if (configured.preset !== 'custom') {
    return formatPresetLabel(configured.preset);
  }
  const parts: string[] = [];
  const foldMode = preflight ? preflight.autoFold.effectiveMode : configured.autoFold;
  const foldThresholds = preflight?.autoFold.thresholds ?? configured.autoFoldThresholds;
  const foldLabel = formatAutoFoldBadgeText(foldMode, foldThresholds);
  if (foldLabel) parts.push(foldLabel);
  for (const key of META_DECISION_OPERATOR_KEYS) {
    const enabled = preflight
      ? preflight.metaDecisionOperators[key].active
      : configured.metaDecisionOperators[key];
    if (enabled) parts.push(formatMetaOperatorChipLabel(key));
  }
  return parts.length > 0 ? parts.join(' + ') : t('loopx.operators.badge.allOff');
}

/**
 * Computes the truthful `Active Operators Badge` view-model for a Managed Session.
 *
 * Invariant: never counts or labels a configured toggle as active while `state !== 'effective'`
 * or when that operator's runtime status is `'permission_denied'` / `'capability_unavailable'`.
 */
export function summarizeActiveOperatorsBadge(
  readback: SessionManagedOperatorsReadback,
): ActiveOperatorsBadgeSummary {
  const { state, configured, effective, pendingNextTurn } = readback;
  const pendingReason = state === 'pending_next_turn' ? (pendingNextTurn?.reason ?? 'awaiting_next_turn_dispatch') : null;

  const stateLabel =
    state === 'effective'
      ? t('loopx.operators.state.effective')
      : state === 'pending_next_turn'
        ? t(
            pendingReason === 'active_turn_in_flight'
              ? 'loopx.operators.state.pendingInFlight'
              : 'loopx.operators.state.pendingDispatch',
          )
        : t('loopx.operators.state.configured');

  const activeAutoFoldText =
    effective.adopted && effective.autoFold.active && effective.autoFold.status === 'effective'
      ? formatAutoFoldBadgeText(effective.autoFold.effectiveMode, effective.autoFold.thresholds)
      : null;

  const activeOperatorKeys = META_DECISION_OPERATOR_KEYS.filter(
    (key) =>
      effective.adopted &&
      effective.metaDecisionOperators[key].active &&
      effective.metaDecisionOperators[key].status === 'effective',
  );

  const activeOperatorChips = activeOperatorKeys.map(formatMetaOperatorChipLabel);
  const activeCount = (activeAutoFoldText ? 1 : 0) + activeOperatorKeys.length;

  const pendingTargetText =
    state === 'pending_next_turn'
      ? t(
          'loopx.operators.badge.pendingTarget',
          summarizeTargetPreview(configured, pendingNextTurn?.preflightEffective ?? null),
        )
      : null;

  const activeDegraded =
    state === 'pending_next_turn' && pendingNextTurn
      ? pendingNextTurn.preflightEffective.degradedOperators
      : effective.degradedOperators;

  return {
    lifecycleState: state,
    stateLabel,
    pendingReason,
    activeAutoFoldText,
    activeOperatorKeys,
    activeOperatorChips,
    activeCount,
    pendingTargetText,
    degraded: activeDegraded,
    source: configured.source,
  };
}
