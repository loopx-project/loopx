import { formatDateTime, t } from '../i18n';

/** Compact countdown for a Core-owned next eligible/run time. */
export function formatWakeLabel(value: string | number | null | undefined, now = Date.now()): string | null {
  if (value == null) return null;
  const at = typeof value === 'number' ? value : Date.parse(value);
  if (!Number.isFinite(at)) return null;
  const delta = at - now;
  if (delta <= 0) return t('loopx.monitors.dueNow');
  if (delta < 60_000) return t('time.soon');
  const minutes = Math.floor(delta / 60_000);
  if (minutes < 60) return t('time.inMinutes', Math.max(1, minutes));
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return t('time.inHours', hours);
  const days = Math.floor(hours / 24);
  if (days < 7) return t('time.inDays', days);
  return formatDateTime(at, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}
