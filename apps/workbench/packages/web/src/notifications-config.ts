/**
 * Pure notification configuration helpers:
 * - One-click presets ("Quiet Steward", "All Realtime", "Web Only")
 * - Optional quiet hours: normalization, validation, and a save payload that stays compatible
 *   with daemons that do not store `quietHours`
 */
import type { PushQuietHours, PushSettings } from './api';

export type NotificationPresetId = 'quiet_steward' | 'all_realtime' | 'web_only';

export const NOTIFICATION_PRESET_IDS: readonly NotificationPresetId[] = [
  'quiet_steward',
  'all_realtime',
  'web_only',
];

const CLOCK_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;
export const SAFE_LARK_PROFILE_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;

export function isValidClockTime(value: string): boolean {
  return CLOCK_RE.test(value.trim());
}

/** Blank means default CLI profile; non-empty values must match safe `lark-cli --profile` syntax. */
export function isValidLarkProfileDraft(value?: string | null): boolean {
  if (value === undefined || value === null) return true;
  const trimmed = value.trim();
  return trimmed.length === 0 || SAFE_LARK_PROFILE_RE.test(trimmed);
}

/**
 * The schedule with a missing or unreadable clock replaced by the default. `timeZone` and
 * `allowP0` are kept only when the daemon sent them: the daemon reads the hours in its own time
 * zone until one is chosen, and this page has no control that chooses one.
 */
export function normalizeQuietHours(qh?: Partial<PushQuietHours> | null): PushQuietHours {
  return {
    enabled: qh?.enabled === true,
    start: typeof qh?.start === 'string' && isValidClockTime(qh.start) ? qh.start.trim() : '23:00',
    end: typeof qh?.end === 'string' && isValidClockTime(qh.end) ? qh.end.trim() : '08:30',
    ...(typeof qh?.timeZone === 'string' && qh.timeZone.trim() ? { timeZone: qh.timeZone.trim() } : {}),
    ...(typeof qh?.allowP0 === 'boolean' ? { allowP0: qh.allowP0 } : {}),
  };
}

/** Off needs nothing. On needs two readable clocks that differ, which is what the daemon requires. */
export function quietHoursIsValid(qh: PushQuietHours): boolean {
  return !qh.enabled || (isValidClockTime(qh.start) && isValidClockTime(qh.end) && qh.start !== qh.end);
}

/**
 * Apply one of the three named notification presets to a PushSettings draft.
 * Preserves recipient, baseUrl, and the quiet hours schedule times.
 */
export function applyNotificationPreset(
  current: PushSettings,
  preset: NotificationPresetId,
  options: { includeQuietHours?: boolean } = {},
): PushSettings {
  const baseQuiet = normalizeQuietHours(current.quietHours);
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
 * Compatible with older daemons that omit `quietHours`: there "Quiet Steward" is its four switches.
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
 * Build the PUT `/api/push/settings` body.
 *
 * `quietHours` is sent only after it was edited in this draft. The daemon merges a quiet hours
 * change into what it saved, so a save that only moved a switch leaves the stored schedule, its
 * time zone included, exactly as it was; a daemon without quiet hours ignores the field.
 */
export function buildPushSettingsSavePayload(
  draft: PushSettings,
  quietHoursTouched: boolean,
): PushSettings {
  const { quietHours, profile, ...rest } = draft;
  const core: PushSettings = profile !== undefined ? { ...rest, profile: profile.trim() } : rest;
  if (!quietHoursTouched || quietHours === undefined) return core;
  return { ...core, quietHours: normalizeQuietHours(quietHours) };
}
