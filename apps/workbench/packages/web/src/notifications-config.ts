/**
 * Pure notification configuration helpers:
 * - One-click presets ("Quiet Steward", "All Realtime", "Web Only")
 * - Optional Quiet Hours normalization, validation, and backward-compatible payload building
 * - Optional Held Pushes extraction (gracefully hidden when backend does not expose held items)
 */
import type { PushHeldRecord, PushQuietHours, PushRecord, PushSettings, PushStatus } from './api';

export type NotificationPresetId = 'quiet_steward' | 'all_realtime' | 'web_only';

export const NOTIFICATION_PRESET_IDS: readonly NotificationPresetId[] = [
  'quiet_steward',
  'all_realtime',
  'web_only',
];

const CLOCK_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;

export function localTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

export function isValidClockTime(value: string): boolean {
  return CLOCK_RE.test(value.trim());
}

export function normalizeQuietHours(
  qh?: Partial<PushQuietHours> | null,
  fallbackTz = localTimeZone(),
): PushQuietHours {
  const start = typeof qh?.start === 'string' && isValidClockTime(qh.start) ? qh.start.trim() : '23:00';
  const end = typeof qh?.end === 'string' && isValidClockTime(qh.end) ? qh.end.trim() : '08:30';
  const timeZone = typeof qh?.timeZone === 'string' && qh.timeZone.trim() ? qh.timeZone.trim() : fallbackTz;
  return {
    enabled: qh?.enabled === true,
    start,
    end,
    timeZone,
    ...(typeof qh?.allowP0 === 'boolean' ? { allowP0: qh.allowP0 } : {}),
  };
}

/**
 * Apply one of the three named notification presets to a PushSettings draft.
 * Preserves recipient, baseUrl, and existing quietHours schedule times.
 */
export function applyNotificationPreset(
  current: PushSettings,
  preset: NotificationPresetId,
  options: { timeZone?: string; includeQuietHours?: boolean } = {},
): PushSettings {
  const tz = options.timeZone ?? localTimeZone();
  const baseQuiet = normalizeQuietHours(current.quietHours, tz);
  const attachQuiet = options.includeQuietHours !== false || current.quietHours !== undefined;

  switch (preset) {
    case 'quiet_steward':
      return {
        ...current,
        enabled: true,
        waiting: true,
        failure: true,
        notice: false,
        scheduled: false,
        ...(attachQuiet ? { quietHours: { ...baseQuiet, enabled: true } } : {}),
      };
    case 'all_realtime':
      return {
        ...current,
        enabled: true,
        waiting: true,
        failure: true,
        notice: true,
        scheduled: true,
        ...(attachQuiet ? { quietHours: { ...baseQuiet, enabled: false } } : {}),
      };
    case 'web_only':
      return {
        ...current,
        enabled: false,
        ...(current.quietHours !== undefined ? { quietHours: { ...baseQuiet, enabled: false } } : {}),
      };
  }
}

/**
 * Identify which preset matches the current PushSettings draft (or null if customized).
 * Compatible with older daemons that omit `quietHours`.
 */
export function detectNotificationPreset(settings: PushSettings): NotificationPresetId | null {
  if (!settings.enabled) return 'web_only';
  const quietOn = settings.quietHours?.enabled === true;
  if (settings.waiting && settings.failure && !settings.notice && !settings.scheduled) {
    return settings.quietHours === undefined || quietOn ? 'quiet_steward' : null;
  }
  if (settings.waiting && settings.failure && settings.notice && settings.scheduled && !quietOn) {
    return 'all_realtime';
  }
  return null;
}

/**
 * Build the PUT `/api/push/settings` body while preserving backward compatibility
 * with older daemons that do not store `quietHours`.
 */
export function buildPushSettingsSavePayload(
  draft: PushSettings,
  serverHadQuietHours: boolean,
  quietHoursTouched: boolean,
): PushSettings {
  const { quietHours, ...core } = draft;
  if (!serverHadQuietHours && !quietHoursTouched && quietHours === undefined) {
    return core;
  }
  if (quietHours === undefined) {
    return core;
  }
  const normalized = normalizeQuietHours(quietHours);
  if (!serverHadQuietHours && !quietHoursTouched && !normalized.enabled) {
    return core;
  }
  return { ...core, quietHours: normalized };
}

export interface HeldPushSummary {
  /** True only when backend explicitly exposes `held`, `heldCount`, or `result: 'held'` records. */
  supported: boolean;
  count: number;
  items: PushHeldRecord[];
}

/**
 * Extract Held Pushes from PushStatus / full records.
 * Returns `{ supported: false, count: 0, items: [] }` on older daemons so the UI stays silently hidden.
 */
export function extractHeldPushSummary(
  status: PushStatus | null,
  records: PushRecord[] | null = null,
): HeldPushSummary {
  const hasExplicitHeld = Array.isArray(status?.held);
  const hasExplicitCount = typeof status?.heldCount === 'number' && Number.isFinite(status.heldCount);
  const heldFromRecords: PushHeldRecord[] = (records ?? status?.records ?? [])
    .filter((r) => r.result === 'held')
    .map((r) => ({
      key: r.key,
      at: r.at,
      kind: r.kind,
      title: r.title,
      reason: r.reason,
    }));

  if (!hasExplicitHeld && !hasExplicitCount && heldFromRecords.length === 0) {
    return { supported: false, count: 0, items: [] };
  }

  const items = hasExplicitHeld ? (status!.held as PushHeldRecord[]) : heldFromRecords;
  const count = hasExplicitCount ? Math.max(status!.heldCount!, items.length) : items.length;
  return { supported: true, count, items };
}
