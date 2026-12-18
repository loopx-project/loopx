import { createHash, randomUUID } from 'node:crypto';
import { chmodSync, existsSync, mkdirSync, readFileSync, renameSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { HttpError } from './errors.js';
import type { Store } from './store.js';
import type { ThreadManager, ThreadView } from './threads.js';

export const STEWARD_CONTEXT_CAPTURE_SCHEMA_VERSION = 'steward_context_capture_v0' as const;
export const STEWARD_CONTEXT_CAPTURE_PAGE_SCHEMA_VERSION = 'steward_context_capture_page_v0' as const;
export const STEWARD_CONTEXT_DELIVERY_SCHEMA_VERSION = 'steward_context_delivery_v0' as const;
export const STEWARD_CONTEXT_DELTA_SCHEMA_VERSION = 'steward_context_delta_v0' as const;
export const STEWARD_BACKGROUND_THREAD_TITLE_PREFIX = '[steward.background]' as const;

export const STEWARD_CONTEXT_DELIVERY_ENV_KEY = 'LOOPX_STEWARD_CONTEXT_DELIVERY';
export const STEWARD_DELTA_DELIVERY_ENV_KEY = 'LOOPX_STEWARD_DELTA_DELIVERY';

/** Pruned supervision-only toolset allowed on anchor-reset `steward.background` rounds (§5.3). */
export const STEWARD_BACKGROUND_PRUNED_TOOLS = [
  'steward_ledger_read',
  'steward_session_read',
  'steward_context_read',
  'steward_task_list',
  'steward_task_review',
  'steward_concern_report',
] as const;

export type StewardBackgroundAllowedTool = (typeof STEWARD_BACKGROUND_PRUNED_TOOLS)[number];

/** Explicitly allowlisted wall-clock observation timestamps stripped during semantic fingerprinting (VerifyTree S2). */
const VOLATILE_TIMESTAMP_KEYS = new Set<string>([
  'observedAt',
  'observed_at',
  'generatedAt',
  'generated_at',
  'checkedAt',
  'checked_at',
  'updatedAt',
  'updated_at',
  'wokenAt',
  'woken_at',
  'scannedAt',
  'scanned_at',
]);

export interface StewardContextDeliveryConfig {
  captureEnabled: boolean;
  deltaEnabled: boolean;
  defaultPageBytes: number;
  maxInlineSegmentChars: number;
}

export function parseStewardContextDeliveryConfig(
  env: NodeJS.ProcessEnv = process.env,
  overrides: Partial<StewardContextDeliveryConfig> = {},
): StewardContextDeliveryConfig {
  const rawMode = env[STEWARD_CONTEXT_DELIVERY_ENV_KEY]?.trim().toLowerCase();
  const legacyMode = env.LOOPX_CONTEXT_DELIVERY?.trim().toLowerCase();
  const captureOff = rawMode === 'off' || rawMode === '0' || rawMode === 'false' || legacyMode === 'off';
  const rawDelta = env[STEWARD_DELTA_DELIVERY_ENV_KEY]?.trim().toLowerCase();
  const legacyDelta = env.LOOPX_MANAGER_DELTA_DELIVERY?.trim().toLowerCase();
  const deltaOff =
    captureOff ||
    rawDelta === 'off' ||
    rawDelta === '0' ||
    rawDelta === 'false' ||
    legacyDelta === 'off';

  return {
    captureEnabled: overrides.captureEnabled ?? !captureOff,
    deltaEnabled: (overrides.captureEnabled ?? !captureOff) && (overrides.deltaEnabled ?? !deltaOff),
    defaultPageBytes: Math.max(512, Math.min(64_000, Math.trunc(overrides.defaultPageBytes ?? 10_000))),
    maxInlineSegmentChars: Math.max(200, Math.trunc(overrides.maxInlineSegmentChars ?? 1_500)),
  };
}

export interface StewardCaptureScope {
  sourceKind: 'main_wake' | 'steward_dispatch' | 'steward_supervision' | 'steward_review';
  sourceId: string;
  goalId: string | null;
  goalInstanceId: string | null;
  parentThreadId: string | null;
}

export interface StewardCaptureEnvelope {
  schemaVersion: typeof STEWARD_CONTEXT_CAPTURE_SCHEMA_VERSION;
  capturedAt: string;
  scope: StewardCaptureScope;
  segments: Record<string, unknown>;
}

export interface StewardCaptureReadReference {
  status: 'not_read';
  captureId: string;
  sha256: string;
  pointer: string;
  byteLength: number;
  command: string;
}

export interface StewardDeltaSectionStub {
  unchangedSinceSnapshot: string;
  readReference: Omit<StewardCaptureReadReference, 'status'>;
}

export interface StewardCaptureWriteReceipt {
  captureId: string;
  sha256: string;
  byteLength: number;
  filePath: string;
  scope: StewardCaptureScope;
  buildReadReference: (pointer: string, sectionValue: unknown) => StewardCaptureReadReference;
}

export interface StewardCapturePageResult {
  ok: true;
  schemaVersion: typeof STEWARD_CONTEXT_CAPTURE_PAGE_SCHEMA_VERSION;
  captureId: string;
  sha256: string;
  selectedPointers: string[];
  offset: number;
  nextOffset: number | null;
  totalBytes: number;
  eof: boolean;
  content: string;
  nextCommand: string | null;
}

function sha256Hex(content: string | Buffer): string {
  return createHash('sha256').update(content).digest('hex');
}

function cloneJsonSafe<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function canonicalJsonValue(value: unknown, stripVolatileTimestamps: boolean): unknown {
  if (value === null || typeof value !== 'object') {
    return value;
  }
  if (Array.isArray(value)) {
    return value.map((item) => canonicalJsonValue(item, stripVolatileTimestamps));
  }
  const obj = value as Record<string, unknown>;
  const sortedKeys = Object.keys(obj).sort();
  const out: Record<string, unknown> = {};
  for (const key of sortedKeys) {
    if (stripVolatileTimestamps && VOLATILE_TIMESTAMP_KEYS.has(key)) {
      continue;
    }
    const child = obj[key];
    if (child !== undefined) {
      out[key] = canonicalJsonValue(child, stripVolatileTimestamps);
    }
  }
  return out;
}

/**
 * Fail-closed semantic fingerprint (VerifyTree S2):
 * strips ONLY explicit wall-clock observation timestamps; any unknown/new field hashes fail-closed.
 */
export function computeStewardSemanticFingerprint(value: unknown): string {
  const canonical = canonicalJsonValue(value, true);
  return sha256Hex(JSON.stringify(canonical));
}

function decodeJsonPointerSegment(seg: string): string {
  return seg.replace(/~1/g, '/').replace(/~0/g, '~');
}

export function resolveJsonPointer(root: unknown, pointer: string): { found: boolean; value: unknown } {
  if (pointer === '' || pointer === '/') return { found: true, value: root };
  if (!pointer.startsWith('/')) {
    throw new HttpError(400, `invalid_json_pointer:${pointer}`);
  }
  const parts = pointer.slice(1).split('/').map(decodeJsonPointerSegment);
  let cursor: unknown = root;
  for (const part of parts) {
    if (cursor === null || typeof cursor !== 'object') {
      return { found: false, value: undefined };
    }
    if (Array.isArray(cursor)) {
      if (!/^(?:0|[1-9]\d*)$/.test(part)) return { found: false, value: undefined };
      const index = Number(part);
      if (index < 0 || index >= cursor.length) return { found: false, value: undefined };
      cursor = cursor[index];
    } else {
      const rec = cursor as Record<string, unknown>;
      if (!Object.prototype.hasOwnProperty.call(rec, part)) {
        return { found: false, value: undefined };
      }
      cursor = rec[part];
    }
  }
  return { found: true, value: cursor };
}

export function buildStewardCaptureCommand(opts: {
  captureId: string;
  sha256: string;
  select?: readonly string[];
  offset?: number;
  pageBytes?: number;
}): string {
  const parts = [
    '"$LOOPX_WORKBENCH_BIN_DIR/loopx-context"',
    'steward-capture',
    opts.captureId,
    '--sha256',
    opts.sha256,
  ];
  for (const ptr of opts.select ?? []) {
    if (ptr) parts.push('--select', `'${ptr.replace(/'/g, "'\\''")}'`);
  }
  if (typeof opts.offset === 'number' && opts.offset > 0) {
    parts.push('--offset', String(Math.trunc(opts.offset)));
  }
  if (typeof opts.pageBytes === 'number' && opts.pageBytes > 0) {
    parts.push('--page-bytes', String(Math.trunc(opts.pageBytes)));
  }
  return parts.join(' ');
}

/**
 * Private `0700`/`0600` lossless multi-segment context capture & SHA-256 JSON-pointer reader (VerifyTree S1 & S4).
 * Never mutates caller input objects and enforces scope-bound ACL for Main Conversation readers.
 */
export class StewardContextCaptureStore {
  readonly captureDir: string;

  constructor(
    dataDir: string,
    private readonly opts: { now?: () => number; defaultPageBytes?: number } = {},
  ) {
    const stewardDir = join(dataDir, 'steward');
    mkdirSync(stewardDir, { recursive: true, mode: 0o700 });
    try {
      chmodSync(stewardDir, 0o700);
    } catch {
      // Best-effort chmod on platforms without POSIX mode bits.
    }
    this.captureDir = join(stewardDir, 'captures');
    mkdirSync(this.captureDir, { recursive: true, mode: 0o700 });
    try {
      chmodSync(this.captureDir, 0o700);
    } catch {
      // Best-effort chmod.
    }
  }

  private validateCaptureId(captureIdRaw: string): string {
    const cleaned = (captureIdRaw ?? '').trim().toLowerCase().replace(/^sha256:/, '');
    if (!/^[a-f0-9]{64}$/.test(cleaned)) {
      throw new HttpError(400, 'invalid_capture_id');
    }
    return cleaned;
  }

  captureSegments(input: {
    scope: StewardCaptureScope;
    segments: Record<string, unknown>;
    capturedAt?: string;
  }): StewardCaptureWriteReceipt {
    // Deep-clone before freezing/serializing so caller objects suffer zero mutation (VerifyTree S1).
    const safeSegments = cloneJsonSafe(input.segments);
    const envelope: StewardCaptureEnvelope = {
      schemaVersion: STEWARD_CONTEXT_CAPTURE_SCHEMA_VERSION,
      capturedAt: input.capturedAt ?? new Date(this.opts.now?.() ?? Date.now()).toISOString(),
      scope: {
        sourceKind: input.scope.sourceKind,
        sourceId: input.scope.sourceId,
        goalId: input.scope.goalId ?? null,
        goalInstanceId: input.scope.goalInstanceId ?? null,
        parentThreadId: input.scope.parentThreadId ?? null,
      },
      segments: safeSegments,
    };
    const canonicalBody = JSON.stringify(canonicalJsonValue(envelope, false));
    const digest = sha256Hex(canonicalBody);
    const filePath = join(this.captureDir, `${digest}.json`);
    if (!existsSync(filePath)) {
      const tmp = `${filePath}.tmp-${process.pid}-${randomUUID().slice(0, 8)}`;
      writeFileSync(tmp, canonicalBody, { encoding: 'utf8', mode: 0o600 });
      try {
        chmodSync(tmp, 0o600);
      } catch {
        // Best-effort chmod.
      }
      renameSync(tmp, filePath);
    }
    const byteLength = Buffer.byteLength(canonicalBody, 'utf8');
    return {
      captureId: digest,
      sha256: digest,
      byteLength,
      filePath,
      scope: envelope.scope,
      buildReadReference: (pointer: string, sectionValue: unknown): StewardCaptureReadReference => {
        const normalizedPtr = pointer.startsWith('/segments/')
          ? pointer
          : `/segments${pointer.startsWith('/') ? pointer : `/${pointer}`}`;
        const sectionBytes = Buffer.byteLength(JSON.stringify(sectionValue ?? null), 'utf8');
        return {
          status: 'not_read',
          captureId: digest,
          sha256: digest,
          pointer: normalizedPtr,
          byteLength: sectionBytes,
          command: buildStewardCaptureCommand({
            captureId: digest,
            sha256: digest,
            select: [normalizedPtr],
          }),
        };
      },
    };
  }

  readCapture(input: {
    captureId: string;
    expectedSha256?: string | null;
    select?: readonly string[] | null;
    offset?: number;
    pageBytes?: number;
    callerScope?: {
      role: 'supervisor' | 'main_conversation';
      threadId?: string;
      goalId?: string;
      goalInstanceId?: string | null;
    };
  }): StewardCapturePageResult {
    const captureId = this.validateCaptureId(input.captureId);
    if (input.expectedSha256) {
      const expected = this.validateCaptureId(input.expectedSha256);
      if (expected !== captureId) {
        throw new HttpError(409, 'capture_integrity_mismatch');
      }
    }
    const filePath = join(this.captureDir, `${captureId}.json`);
    if (!existsSync(filePath) || !statSync(filePath).isFile()) {
      throw new HttpError(404, 'capture_not_found');
    }
    const rawBuffer = readFileSync(filePath);
    const actualSha256 = sha256Hex(rawBuffer);
    if (actualSha256 !== captureId) {
      throw new HttpError(409, 'capture_integrity_mismatch');
    }
    let envelope: StewardCaptureEnvelope;
    try {
      envelope = JSON.parse(rawBuffer.toString('utf8')) as StewardCaptureEnvelope;
    } catch {
      throw new HttpError(409, 'capture_corrupted_json');
    }
    if (envelope?.schemaVersion !== STEWARD_CONTEXT_CAPTURE_SCHEMA_VERSION) {
      throw new HttpError(409, 'unsupported_capture_schema');
    }

    // Scope isolation for Main Conversation callers: only read captures belonging to this exact thread/Goal instance.
    if (input.callerScope?.role === 'main_conversation') {
      const scope = envelope.scope;
      if (
        !scope ||
        (scope.parentThreadId && scope.parentThreadId !== input.callerScope.threadId) ||
        (scope.goalId && scope.goalId !== input.callerScope.goalId) ||
        ((scope.goalInstanceId ?? null) !== null &&
          input.callerScope.goalInstanceId !== undefined &&
          scope.goalInstanceId !== input.callerScope.goalInstanceId)
      ) {
        throw new HttpError(403, 'capture_scope_forbidden');
      }
    }

    const pointers = (input.select ?? []).map((p) => p.trim()).filter(Boolean);
    let viewPayload: unknown;
    if (pointers.length === 0) {
      viewPayload = envelope;
    } else {
      const selections: Array<{ pointer: string; value: unknown }> = [];
      for (const ptr of pointers) {
        const effectivePtr =
          ptr.startsWith('/segments/') || ptr === '/segments' || ptr === '/scope' || ptr === '/capturedAt'
            ? ptr
            : `/segments${ptr.startsWith('/') ? ptr : `/${ptr}`}`;
        const resolved = resolveJsonPointer(envelope, effectivePtr);
        if (!resolved.found) {
          throw new HttpError(404, `capture_pointer_not_found:${ptr}`);
        }
        selections.push({ pointer: effectivePtr, value: resolved.value });
      }
      viewPayload = {
        schemaVersion: 'steward_context_selection_v0',
        captureId,
        selections,
      };
    }

    const serialized = Buffer.from(JSON.stringify(viewPayload), 'utf8');
    const totalBytes = serialized.length;
    const pageBytes = Math.max(
      256,
      Math.min(64_000, Math.trunc(input.pageBytes ?? this.opts.defaultPageBytes ?? 10_000)),
    );
    const offset = Math.max(0, Math.trunc(input.offset ?? 0));
    if (offset > totalBytes) {
      throw new HttpError(400, 'capture_offset_out_of_range');
    }

    // Slice cleanly on UTF-8 codepoint boundaries so multi-byte CJK characters never split mid-sequence.
    let end = Math.min(totalBytes, offset + pageBytes);
    if (end < totalBytes) {
      while (end > offset && (serialized[end]! & 0b1100_0000) === 0b1000_0000) {
        end -= 1;
      }
      if (end === offset) {
        end = Math.min(totalBytes, offset + pageBytes);
      }
    }
    const content = serialized.subarray(offset, end).toString('utf8');
    const eof = end >= totalBytes;
    const nextOffset = eof ? null : end;
    return {
      ok: true,
      schemaVersion: STEWARD_CONTEXT_CAPTURE_PAGE_SCHEMA_VERSION,
      captureId,
      sha256: actualSha256,
      selectedPointers: pointers,
      offset,
      nextOffset,
      totalBytes,
      eof,
      content,
      nextCommand:
        nextOffset === null
          ? null
          : buildStewardCaptureCommand({
              captureId,
              sha256: actualSha256,
              select: pointers,
              offset: nextOffset,
              pageBytes,
            }),
    };
  }
}

export interface StewardSessionIdentity {
  threadId: string;
  agentSessionId: string | null;
  goalId: string | null;
  goalInstanceId: string | null;
  permissionScope: string | null;
}

export interface CommittedStewardDeltaBaseline {
  sessionIdentityKey: string;
  sessionIdentity: StewardSessionIdentity;
  snapshotId: string;
  captureId: string;
  committedTurnId: string;
  sectionFingerprints: Record<string, string>;
  committedAt: string;
}

export interface PendingStewardDeltaCommit {
  channelKey: string;
  expectedIdentityKey: string;
  sessionIdentity: StewardSessionIdentity;
  snapshotId: string;
  captureId: string;
  sectionFingerprints: Record<string, string>;
}

function nonSessionIdentityKey(identity: StewardSessionIdentity): string {
  return JSON.stringify([
    identity.threadId,
    identity.goalId ?? '',
    identity.goalInstanceId ?? '',
    identity.permissionScope ?? '',
  ]);
}

export function buildStewardSessionIdentityKey(identity: StewardSessionIdentity): string {
  return JSON.stringify([
    identity.threadId,
    identity.agentSessionId ?? '',
    identity.goalId ?? '',
    identity.goalInstanceId ?? '',
    identity.permissionScope ?? '',
  ]);
}

/**
 * Commit-after-completion semantic delta baseline tracker (VerifyTree S2 & S5).
 * Failed, interrupted, or rolled-over sessions never advance or reuse stale baselines.
 */
export class StewardDeltaDeliveryTracker {
  private readonly committed = new Map<string, CommittedStewardDeltaBaseline>();
  private readonly pendingByTurn = new Map<string, PendingStewardDeltaCommit>();

  constructor(private readonly opts: { now?: () => number } = {}) {}

  private keyFor(channel: string, threadId: string): string {
    return `${channel}::${threadId}`;
  }

  getCommittedBaseline(channel: string, identity: StewardSessionIdentity): CommittedStewardDeltaBaseline | null {
    const mapKey = this.keyFor(channel, identity.threadId);
    const existing = this.committed.get(mapKey);
    if (!existing) return null;
    if (nonSessionIdentityKey(existing.sessionIdentity) !== nonSessionIdentityKey(identity)) {
      // Goal rebind, Goal instance replacement, or permission change: reset fail-closed.
      this.committed.delete(mapKey);
      return null;
    }
    const prevSess = existing.sessionIdentity.agentSessionId;
    const currSess = identity.agentSessionId;
    if (prevSess === null && currSess !== null) {
      // Mirror `Injections.needed`: Turn 1 may commit before async `onSessionId` lands on the same session.
      existing.sessionIdentity = { ...existing.sessionIdentity, agentSessionId: currSess };
      existing.sessionIdentityKey = buildStewardSessionIdentityKey(existing.sessionIdentity);
    } else if (prevSess !== null && currSess !== prevSess) {
      // Session rollover or session cleared: reset fail-closed.
      this.committed.delete(mapKey);
      return null;
    }
    return existing;
  }

  prepareTurnDelta(input: {
    channel: string;
    identity: StewardSessionIdentity;
    captureId: string;
    sections: Record<string, unknown>;
    deltaEnabled: boolean;
  }): {
    primed: boolean;
    previousBaseline: CommittedStewardDeltaBaseline | null;
    snapshotId: string;
    unchangedSectionKeys: Set<string>;
    sectionFingerprints: Record<string, string>;
    pendingCommit: PendingStewardDeltaCommit;
  } {
    const sectionFingerprints: Record<string, string> = {};
    for (const [key, value] of Object.entries(input.sections)) {
      sectionFingerprints[key] = computeStewardSemanticFingerprint(value);
    }
    const prev = input.deltaEnabled ? this.getCommittedBaseline(input.channel, input.identity) : null;
    const unchangedSectionKeys = new Set<string>();
    if (prev) {
      for (const [key, fp] of Object.entries(sectionFingerprints)) {
        if (prev.sectionFingerprints[key] === fp) {
          unchangedSectionKeys.add(key);
        }
      }
    }
    const snapshotId = `snap_${input.captureId.slice(0, 16)}`;
    const channelKey = this.keyFor(input.channel, input.identity.threadId);
    const pendingCommit: PendingStewardDeltaCommit = {
      channelKey,
      expectedIdentityKey: buildStewardSessionIdentityKey(input.identity),
      sessionIdentity: { ...input.identity },
      snapshotId,
      captureId: input.captureId,
      sectionFingerprints,
    };
    return {
      primed: prev !== null,
      previousBaseline: prev,
      snapshotId,
      unchangedSectionKeys,
      sectionFingerprints,
      pendingCommit,
    };
  }

  bindPendingTurn(turnId: string, pending: PendingStewardDeltaCommit, liveAgentSessionId?: string | null): void {
    if (!turnId) return;
    const mergedIdentity: StewardSessionIdentity = {
      ...pending.sessionIdentity,
      agentSessionId: liveAgentSessionId ?? pending.sessionIdentity.agentSessionId,
    };
    this.pendingByTurn.set(turnId, {
      ...pending,
      sessionIdentity: mergedIdentity,
      expectedIdentityKey: buildStewardSessionIdentityKey(mergedIdentity),
    });
  }

  commitCompletedTurn(turnId: string, liveIdentity: StewardSessionIdentity): boolean {
    const pending = this.pendingByTurn.get(turnId);
    this.pendingByTurn.delete(turnId);
    if (!pending) return false;
    if (nonSessionIdentityKey(pending.sessionIdentity) !== nonSessionIdentityKey(liveIdentity)) {
      this.committed.delete(pending.channelKey);
      return false;
    }
    const prevSess = pending.sessionIdentity.agentSessionId;
    const currSess = liveIdentity.agentSessionId;
    if (prevSess !== null && currSess !== prevSess) {
      this.committed.delete(pending.channelKey);
      return false;
    }
    const liveKey = buildStewardSessionIdentityKey(liveIdentity);
    this.committed.set(pending.channelKey, {
      sessionIdentityKey: liveKey,
      sessionIdentity: { ...liveIdentity },
      snapshotId: pending.snapshotId,
      captureId: pending.captureId,
      committedTurnId: turnId,
      sectionFingerprints: pending.sectionFingerprints,
      committedAt: new Date(this.opts.now?.() ?? Date.now()).toISOString(),
    });
    return true;
  }

  abortPendingTurn(turnId: string): void {
    this.pendingByTurn.delete(turnId);
  }

  resetThread(threadId: string, channel?: string): void {
    if (channel) {
      this.committed.delete(this.keyFor(channel, threadId));
    } else {
      const suffix = `::${threadId}`;
      for (const key of this.committed.keys()) {
        if (key.endsWith(suffix)) this.committed.delete(key);
      }
    }
    for (const [turnId, pending] of this.pendingByTurn.entries()) {
      if (pending.sessionIdentity.threadId === threadId && (!channel || pending.channelKey === this.keyFor(channel, threadId))) {
        this.pendingByTurn.delete(turnId);
      }
    }
  }
}

export interface StewardBackgroundAnchorRecord {
  scopeKey: string;
  anchorId: string;
  epochDigest: string;
  agentId: string;
  modelId: string | null;
  anchorThreadId: string | null;
  anchorTurnId: string | null;
  allowedTools: StewardBackgroundAllowedTool[];
  resetStrategy: 'anchored_fork' | 'fresh_epoch_thread';
  roundCount: number;
  round1InputBytes: number;
  round1UncachedTokens: number | null;
  latestInputBytes: number;
  latestUncachedTokens: number | null;
  inputByteDriftRatio: number;
  uncachedTokenDriftRatio: number | null;
  createdAt: string;
  updatedAt: string;
}

interface AnchorRow {
  scope_key: string;
  anchor_id: string;
  epoch_digest: string;
  agent_id: string;
  model_id: string | null;
  anchor_thread_id: string | null;
  anchor_turn_id: string | null;
  allowed_tools_json: string;
  reset_strategy: string;
  round_count: number;
  round1_input_bytes: number;
  round1_uncached_tokens: number | null;
  latest_input_bytes: number;
  latest_uncached_tokens: number | null;
  created_at: string;
  updated_at: string;
}

export function isStewardBackgroundThreadTitle(title: string | null | undefined): boolean {
  return typeof title === 'string' && title.startsWith(STEWARD_BACKGROUND_THREAD_TITLE_PREFIX);
}

export function assertPrunedSupervisorTools(tools: readonly string[]): StewardBackgroundAllowedTool[] {
  const allowedSet = new Set<string>(STEWARD_BACKGROUND_PRUNED_TOOLS);
  const out: StewardBackgroundAllowedTool[] = [];
  for (const raw of tools) {
    const tool = raw.trim();
    if (!allowedSet.has(tool)) {
      throw new HttpError(403, `forbidden_steward_background_tool:${tool}`);
    }
    if (!out.includes(tool as StewardBackgroundAllowedTool)) {
      out.push(tool as StewardBackgroundAllowedTool);
    }
  }
  return out;
}

/**
 * First-turn epoch anchor reset manager for `steward.background` supervision & independent review rounds
 * (`steward-unified-entry-v0` §5.3, §9 A3, §10).
 * Bounds per-round prompt tokens across hundreds of rounds (`< 10%` drift at round 200) and enforces
 * the pruned read-only supervision toolset.
 */
export class StewardBackgroundAnchorManager {
  private readonly now: () => number;

  constructor(
    private readonly deps: {
      store: Store;
      manager?: ThreadManager;
      captures: StewardContextCaptureStore;
      now?: () => number;
    },
  ) {
    this.now = deps.now ?? Date.now;
    this.initSchema();
  }

  private initSchema(): void {
    this.deps.store.db.exec(`
      CREATE TABLE IF NOT EXISTS steward_background_anchors (
        scope_key TEXT PRIMARY KEY,
        anchor_id TEXT NOT NULL,
        epoch_digest TEXT NOT NULL,
        agent_id TEXT NOT NULL,
        model_id TEXT,
        anchor_thread_id TEXT,
        anchor_turn_id TEXT,
        allowed_tools_json TEXT NOT NULL,
        reset_strategy TEXT NOT NULL,
        round_count INTEGER NOT NULL DEFAULT 0,
        round1_input_bytes INTEGER NOT NULL DEFAULT 0,
        round1_uncached_tokens INTEGER,
        latest_input_bytes INTEGER NOT NULL DEFAULT 0,
        latest_uncached_tokens INTEGER,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
      );
    `);
  }

  private rowToRecord(row: AnchorRow): StewardBackgroundAnchorRecord {
    const round1Bytes = Math.max(1, row.round1_input_bytes);
    const byteDrift = (row.latest_input_bytes - round1Bytes) / round1Bytes;
    const uncachedDrift =
      row.round1_uncached_tokens !== null &&
      row.round1_uncached_tokens > 0 &&
      row.latest_uncached_tokens !== null
        ? (row.latest_uncached_tokens - row.round1_uncached_tokens) / row.round1_uncached_tokens
        : null;
    let allowedTools: StewardBackgroundAllowedTool[] = [...STEWARD_BACKGROUND_PRUNED_TOOLS];
    try {
      allowedTools = assertPrunedSupervisorTools(JSON.parse(row.allowed_tools_json) as string[]);
    } catch {
      allowedTools = [...STEWARD_BACKGROUND_PRUNED_TOOLS];
    }
    return {
      scopeKey: row.scope_key,
      anchorId: row.anchor_id,
      epochDigest: row.epoch_digest,
      agentId: row.agent_id,
      modelId: row.model_id,
      anchorThreadId: row.anchor_thread_id,
      anchorTurnId: row.anchor_turn_id,
      allowedTools,
      resetStrategy: row.reset_strategy === 'anchored_fork' ? 'anchored_fork' : 'fresh_epoch_thread',
      roundCount: row.round_count,
      round1InputBytes: row.round1_input_bytes,
      round1UncachedTokens: row.round1_uncached_tokens,
      latestInputBytes: row.latest_input_bytes,
      latestUncachedTokens: row.latest_uncached_tokens,
      inputByteDriftRatio: Number(byteDrift.toFixed(4)),
      uncachedTokenDriftRatio: uncachedDrift === null ? null : Number(uncachedDrift.toFixed(4)),
      createdAt: row.created_at,
      updatedAt: row.updated_at,
    };
  }

  getAnchor(scopeKey: string): StewardBackgroundAnchorRecord | null {
    const row = this.deps.store.db
      .prepare(`SELECT * FROM steward_background_anchors WHERE scope_key = ?`)
      .get(scopeKey) as unknown as AnchorRow | undefined;
    return row ? this.rowToRecord(row) : null;
  }

  listAnchors(): StewardBackgroundAnchorRecord[] {
    const rows = this.deps.store.db
      .prepare(`SELECT * FROM steward_background_anchors ORDER BY updated_at DESC`)
      .all() as unknown as AnchorRow[];
    return rows.map((r) => this.rowToRecord(r));
  }

  resetAnchor(scopeKey: string): boolean {
    const res = this.deps.store.db
      .prepare(`DELETE FROM steward_background_anchors WHERE scope_key = ?`)
      .run(scopeKey);
    return res.changes > 0;
  }

  computeEpochDigest(input: {
    systemAnchorPrompt: string;
    agentId: string;
    modelId?: string | null;
    allowedTools?: readonly string[];
  }): string {
    const tools = assertPrunedSupervisorTools(input.allowedTools ?? STEWARD_BACKGROUND_PRUNED_TOOLS);
    return sha256Hex(
      JSON.stringify({
        systemAnchorPrompt: input.systemAnchorPrompt.trim(),
        agentId: input.agentId.trim(),
        modelId: input.modelId ?? null,
        allowedTools: tools,
      }),
    );
  }

  /**
   * Prepare and record one anchor-reset background round:
   * - Resets to Turn 1 automatically whenever `epochDigest` changes (new instructions/toolset/agent/model).
   * - Offloads oversized batch sections losslessly into `StewardContextCaptureStore` so round 200 stays compact.
   * - Executes the supplied round runner on a clean Turn-1 epoch state (never appending onto prior round transcripts).
   */
  async runAnchoredRound<T>(input: {
    scopeKey: string;
    agentId: string;
    modelId?: string | null;
    systemAnchorPrompt: string;
    allowedTools?: readonly string[];
    batchState: Record<string, unknown>;
    offloadThresholdBytes?: number;
    resetStrategy?: 'anchored_fork' | 'fresh_epoch_thread';
    captureScope?: Partial<StewardCaptureScope>;
    execute: (roundPrompt: string, meta: {
      roundNumber: number;
      anchorId: string;
      epochReset: boolean;
      captureId: string | null;
      allowedTools: StewardBackgroundAllowedTool[];
    }) => Promise<{ result: T; uncachedInputTokens?: number | null; anchorThreadId?: string | null; anchorTurnId?: string | null }>;
  }): Promise<{
    result: T;
    anchor: StewardBackgroundAnchorRecord;
    epochReset: boolean;
    captureId: string | null;
    promptBytes: number;
  }> {
    const allowedTools = assertPrunedSupervisorTools(input.allowedTools ?? STEWARD_BACKGROUND_PRUNED_TOOLS);
    const epochDigest = this.computeEpochDigest({
      systemAnchorPrompt: input.systemAnchorPrompt,
      agentId: input.agentId,
      modelId: input.modelId ?? null,
      allowedTools,
    });
    const existingRow = this.deps.store.db
      .prepare(`SELECT * FROM steward_background_anchors WHERE scope_key = ?`)
      .get(input.scopeKey) as unknown as AnchorRow | undefined;
    const epochReset = !existingRow || existingRow.epoch_digest !== epochDigest;
    const anchorId = epochReset ? `anchor_${epochDigest.slice(0, 16)}` : existingRow.anchor_id;
    const roundNumber = epochReset ? 1 : existingRow.round_count + 1;

    // Offload heavy batch segments above threshold into private lossless capture so every round prompt stays fixed-size.
    const threshold = Math.max(512, Math.trunc(input.offloadThresholdBytes ?? 2_000));
    const rawBatchBytes = Buffer.byteLength(JSON.stringify(input.batchState), 'utf8');
    let captureId: string | null = null;
    const wireBatch: Record<string, unknown> = {};
    let captureReceipt: StewardCaptureWriteReceipt | null = null;

    if (rawBatchBytes > threshold) {
      captureReceipt = this.deps.captures.captureSegments({
        scope: {
          sourceKind: input.captureScope?.sourceKind ?? 'steward_supervision',
          sourceId: input.captureScope?.sourceId ?? `${input.scopeKey}:r${roundNumber}`,
          goalId: input.captureScope?.goalId ?? null,
          goalInstanceId: input.captureScope?.goalInstanceId ?? null,
          parentThreadId: input.captureScope?.parentThreadId ?? null,
        },
        segments: input.batchState,
      });
      captureId = captureReceipt.captureId;
    }

    for (const [key, value] of Object.entries(input.batchState)) {
      const segBytes = Buffer.byteLength(JSON.stringify(value ?? null), 'utf8');
      if (captureReceipt && segBytes > Math.floor(threshold / 2)) {
        wireBatch[key] = captureReceipt.buildReadReference(`/${key}`, value);
      } else {
        wireBatch[key] = value;
      }
    }

    const roundPrompt = [
      input.systemAnchorPrompt.trim(),
      `[steward.background anchor=${anchorId} tools=${allowedTools.join(',')}]`,
      '<steward-batch-state>',
      JSON.stringify(wireBatch),
      '</steward-batch-state>',
    ].join('\n');
    const promptBytes = Buffer.byteLength(roundPrompt, 'utf8');

    const executed = await input.execute(roundPrompt, {
      roundNumber,
      anchorId,
      epochReset,
      captureId,
      allowedTools,
    });

    const nowIso = new Date(this.now()).toISOString();
    const uncached =
      typeof executed.uncachedInputTokens === 'number' && Number.isFinite(executed.uncachedInputTokens)
        ? Math.max(0, Math.round(executed.uncachedInputTokens))
        : null;
    const round1InputBytes = epochReset ? promptBytes : existingRow.round1_input_bytes;
    const round1Uncached = epochReset
      ? uncached
      : existingRow.round1_uncached_tokens ?? uncached;
    const anchorThreadId =
      executed.anchorThreadId !== undefined
        ? executed.anchorThreadId
        : epochReset
          ? null
          : existingRow.anchor_thread_id;
    const anchorTurnId =
      executed.anchorTurnId !== undefined
        ? executed.anchorTurnId
        : epochReset
          ? null
          : existingRow.anchor_turn_id;
    const resetStrategy = input.resetStrategy ?? 'fresh_epoch_thread';

    this.deps.store.db
      .prepare(
        `INSERT INTO steward_background_anchors (
          scope_key, anchor_id, epoch_digest, agent_id, model_id,
          anchor_thread_id, anchor_turn_id, allowed_tools_json, reset_strategy,
          round_count, round1_input_bytes, round1_uncached_tokens,
          latest_input_bytes, latest_uncached_tokens, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(scope_key) DO UPDATE SET
          anchor_id = excluded.anchor_id,
          epoch_digest = excluded.epoch_digest,
          agent_id = excluded.agent_id,
          model_id = excluded.model_id,
          anchor_thread_id = excluded.anchor_thread_id,
          anchor_turn_id = excluded.anchor_turn_id,
          allowed_tools_json = excluded.allowed_tools_json,
          reset_strategy = excluded.reset_strategy,
          round_count = excluded.round_count,
          round1_input_bytes = excluded.round1_input_bytes,
          round1_uncached_tokens = excluded.round1_uncached_tokens,
          latest_input_bytes = excluded.latest_input_bytes,
          latest_uncached_tokens = excluded.latest_uncached_tokens,
          updated_at = excluded.updated_at`,
      )
      .run(
        input.scopeKey,
        anchorId,
        epochDigest,
        input.agentId,
        input.modelId ?? null,
        anchorThreadId,
        anchorTurnId,
        JSON.stringify(allowedTools),
        resetStrategy,
        roundNumber,
        round1InputBytes,
        round1Uncached,
        promptBytes,
        uncached,
        epochReset ? nowIso : existingRow.created_at,
        nowIso,
      );

    return {
      result: executed.result,
      anchor: this.getAnchor(input.scopeKey)!,
      epochReset,
      captureId,
      promptBytes,
    };
  }

  /** Helper predicate for `StewardSupervisionService.isInternalThread` so transient background threads are never recursively supervised. */
  isAnchorInternalThread(thread: Pick<ThreadView, 'id' | 'title'>): boolean {
    if (isStewardBackgroundThreadTitle(thread.title)) return true;
    const row = this.deps.store.db
      .prepare(`SELECT 1 FROM steward_background_anchors WHERE anchor_thread_id = ? LIMIT 1`)
      .get(thread.id);
    return Boolean(row);
  }
}
