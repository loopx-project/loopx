/**
 * Native Configuration Backup, Snapshot Comparison, and Full State Archive Inspection client
 * over LoopX Core's loopback HTTP APIs:
 * - `/api/loopx/api/chat/configuration-backup/{export,compare,restore}`
 * - `/api/loopx/api/chat/state-recovery/{profile,archive,manifest,verify,read}` and `/api/loopx/api/chat/state-recovery`
 *
 * State recovery audits are validated through the single TypeScript control-plane contract owner
 * (`loopx/control_plane/state_recovery_contract.ts`). Isolated checkpoints never activate live
 * settings or resume Goal execution.
 */
import { loopxApiPath } from './host-url';
import {
  decodeStateRecoveryAudit,
  type RecoveryComponent,
  type RecoveryMeasurements,
  type StateRecoveryAudit,
} from '../../../../../../loopx/control_plane/state_recovery_contract.ts';
import { localeTag } from '../i18n';

export type { RecoveryComponent, RecoveryMeasurements, StateRecoveryAudit };

export const MAX_BACKUP_COMPARISON_BYTES = 64 * 1024 * 1024;
const CONFIG_BACKUP_BASE = '/api/loopx/api/chat/configuration-backup';
const STATE_RECOVERY_BASE = '/api/loopx/api/chat/state-recovery';
const CHECKPOINT_REF_PATTERN = /^[a-f0-9]{32}$/;

export class BackupApiError extends Error {
  readonly status: number;
  readonly errorCode: string;
  readonly payload: Record<string, unknown>;

  constructor(message: string, status: number, errorCode: string, payload: Record<string, unknown>) {
    super(message);
    this.name = 'BackupApiError';
    this.status = status;
    this.errorCode = errorCode;
    this.payload = payload;
  }
}

export interface ConfigurationBackupResult {
  ok: boolean;
  status?: string;
  goal_count: number;
  machine_configuration_present: boolean;
  sha256: string;
  checkpoint_ref?: string;
}

export interface ConfigurationBackupExport extends ConfigurationBackupResult {
  backup: Record<string, unknown>;
}

export interface ConfigurationBackupDiffEntry {
  path: string;
  before_present: boolean;
  after_present: boolean;
  before?: unknown;
  after?: unknown;
}

export interface ConfigurationBackupComparison {
  ok: boolean;
  status: 'compared';
  before_sha256: string;
  after_sha256: string;
  before_goal_ids: string[];
  after_goal_ids: string[];
  only_in_before: string[];
  only_in_after: string[];
  before_machine_configuration_present: boolean;
  after_machine_configuration_present: boolean;
  change_count: number;
  changes: ConfigurationBackupDiffEntry[];
}

export interface StateRecoveryProfile {
  supported: boolean;
  activation_available: false;
  maximum_archive_bytes?: number;
  maximum_manifest_bytes?: number;
}

export interface StateRecoveryResult extends StateRecoveryAudit {
  checkpoint_ref: string;
  historical_readback?: boolean;
}

export interface RecoveryHistoryItem {
  checkpoint_ref: string;
  available: boolean;
  observed_at?: string;
  summary?: StateRecoveryAudit['summary'];
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {};
}

export function parseConfigurationSnapshotText(text: string): Record<string, unknown> {
  const parsed: unknown = JSON.parse(text);
  if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') {
    throw new BackupApiError('Select a configuration snapshot JSON object.', 400, 'invalid_snapshot_json', {});
  }
  return parsed as Record<string, unknown>;
}

function authHeaders(token: string | undefined, contentType?: string): Record<string, string> {
  return {
    Authorization: `Bearer ${token ?? ''}`,
    'Accept-Language': localeTag(),
    ...(contentType ? { 'Content-Type': contentType } : {}),
  };
}

async function requestJson<T>(
  token: string | undefined,
  url: string,
  init: { method?: 'GET' | 'POST'; body?: string | Blob | ArrayBuffer; contentType?: string } = {},
): Promise<T> {
  const res = await fetch(loopxApiPath(url), {
    method: init.method ?? 'GET',
    headers: authHeaders(token, init.contentType),
    ...(init.body !== undefined ? { body: init.body } : {}),
  });
  const raw = await res.json().catch(() => ({}));
  const payload = asRecord(raw);
  if (!res.ok) {
    const code = typeof payload.error_code === 'string' && payload.error_code
      ? payload.error_code
      : typeof payload.error === 'string' && payload.error
        ? payload.error
        : `http_${res.status}`;
    const message = typeof payload.message === 'string' && payload.message
      ? payload.message
      : typeof payload.error === 'string' && payload.error
        ? payload.error
        : `HTTP ${res.status}`;
    throw new BackupApiError(message, res.status, code, payload);
  }
  return raw as T;
}

export function exportConfigurationBackup(
  token: string | undefined,
  goalIds?: string[],
): Promise<ConfigurationBackupExport> {
  return requestJson<ConfigurationBackupExport>(token, `${CONFIG_BACKUP_BASE}/export`, {
    method: 'POST',
    contentType: 'application/json',
    body: JSON.stringify(goalIds === undefined ? {} : { goal_ids: goalIds }),
  });
}

export function compareConfigurationSnapshots(
  token: string | undefined,
  before: Record<string, unknown>,
  after: Record<string, unknown>,
): Promise<ConfigurationBackupComparison> {
  const body = JSON.stringify({ before, after });
  if (new TextEncoder().encode(body).byteLength > MAX_BACKUP_COMPARISON_BYTES) {
    return Promise.reject(new BackupApiError(
      'Combined configuration snapshots exceed the 64 MiB comparison limit.',
      413,
      'comparison_size_exceeded',
      {},
    ));
  }
  return requestJson<ConfigurationBackupComparison>(token, `${CONFIG_BACKUP_BASE}/compare`, {
    method: 'POST',
    contentType: 'application/json',
    body,
  });
}

export function restoreConfigurationCheckpoint(
  token: string | undefined,
  backup: Record<string, unknown>,
  execute: boolean,
): Promise<ConfigurationBackupResult> {
  return requestJson<ConfigurationBackupResult>(token, `${CONFIG_BACKUP_BASE}/restore`, {
    method: 'POST',
    contentType: 'application/json',
    body: JSON.stringify({ backup, expected_sha256: backup.sha256, execute }),
  });
}

export async function fetchStateRecoveryProfile(token: string | undefined): Promise<StateRecoveryProfile> {
  const raw = await requestJson<StateRecoveryProfile>(token, `${STATE_RECOVERY_BASE}/profile`);
  if (typeof raw.supported !== 'boolean' || raw.activation_available !== false) {
    throw new BackupApiError('Recovery profile is invalid.', 502, 'recovery_profile_invalid', asRecord(raw));
  }
  return raw;
}

export function uploadRecoveryInput(
  token: string | undefined,
  file: Blob,
  kind: 'archive' | 'manifest',
): Promise<{ input_ref: string; checkpoint_ref?: string }> {
  return requestJson<{ input_ref: string; checkpoint_ref?: string }>(token, `${STATE_RECOVERY_BASE}/${kind}`, {
    method: 'POST',
    contentType: 'application/octet-stream',
    body: file,
  });
}

function decodeVerifiedRecoveryResult(value: unknown): StateRecoveryResult {
  const audit = decodeStateRecoveryAudit(value);
  if (typeof audit.checkpoint_ref !== 'string' || !CHECKPOINT_REF_PATTERN.test(audit.checkpoint_ref)) {
    throw new BackupApiError('Recovery checkpoint reference is invalid.', 502, 'recovery_checkpoint_ref_invalid', asRecord(value));
  }
  return audit as StateRecoveryResult;
}

export async function inspectStateBackup(
  token: string | undefined,
  archiveRef: string,
  manifestRef: string,
): Promise<StateRecoveryResult> {
  const raw = await requestJson<unknown>(token, `${STATE_RECOVERY_BASE}/verify`, {
    method: 'POST',
    contentType: 'application/json',
    body: JSON.stringify({ archive_ref: archiveRef, manifest_ref: manifestRef, execute: true }),
  });
  return decodeVerifiedRecoveryResult(raw);
}

export async function readStateRecovery(
  token: string | undefined,
  checkpointRef: string,
): Promise<StateRecoveryResult> {
  const raw = await requestJson<unknown>(token, `${STATE_RECOVERY_BASE}/read`, {
    method: 'POST',
    contentType: 'application/json',
    body: JSON.stringify({ checkpoint_ref: checkpointRef }),
  });
  return decodeVerifiedRecoveryResult(raw);
}

export function listStateRecoveries(
  token: string | undefined,
): Promise<{ items: RecoveryHistoryItem[]; has_more: boolean }> {
  return requestJson<{ items: RecoveryHistoryItem[]; has_more: boolean }>(token, STATE_RECOVERY_BASE);
}
