import type { PushKind } from './push.js';

/**
 * Which pushes may wait, when they wait, and how several become one message.
 * Nothing here reads the clock or the network: every function is given the time it needs.
 */

export type PushTier = 'p0' | 'p1';

/** p0: someone is waited for, or something broke. p1: worth knowing, never worth waking anyone or ringing twice. */
const tiers: Record<PushKind, PushTier> = {
  approval: 'p0', question: 'p0', plan: 'p0', confirmation: 'p0', failure: 'p0', snooze: 'p0', test: 'p0',
  notice: 'p1', scheduled: 'p1', morning: 'p1', evening: 'p1',
};
export const tierOf = (kind: PushKind): PushTier => tiers[kind];

// --- quiet hours ---

export interface QuietHours {
  enabled: boolean;
  /** When quiet time begins, as `HH:mm` in `timeZone`. */
  start: string;
  /** When it ends. Earlier than `start` means the night crosses midnight. */
  end: string;
  /** An IANA zone such as `Asia/Shanghai`; left out, the daemon's own zone. */
  timeZone?: string;
  /** Urgent pushes still go out at night. Off, they wait with the routine ones. */
  allowP0?: boolean;
}
export const DEFAULT_QUIET_HOURS: Readonly<QuietHours> = { enabled: false, start: '23:00', end: '08:30', allowP0: true };

const CLOCK = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
export const isClock = (value: unknown): value is string => typeof value === 'string' && CLOCK.test(value);
const clockMinutes = (clock: string) => Number(clock.slice(0, 2)) * 60 + Number(clock.slice(3));

const known = new Set<string>();
/** Whether the calendar knows a zone; one it does not would otherwise fail every push that reads it. */
export function isTimeZone(zone: string): boolean {
  if (!known.has(zone)) {
    try { new Intl.DateTimeFormat('en-US', { timeZone: zone }); } catch { return false; }
    known.add(zone);
  }
  return true;
}

const clocks = new Map<string, Intl.DateTimeFormat>();
function minuteOfDay(now: number, zone?: string): number {
  const name = zone && isTimeZone(zone) ? zone : '';
  let clock = clocks.get(name);
  if (!clock) {
    clock = new Intl.DateTimeFormat('en-US', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23', ...(name ? { timeZone: name } : {}) });
    clocks.set(name, clock);
  }
  const parts = clock.formatToParts(new Date(now));
  return Number(parts.find(part => part.type === 'hour')!.value) * 60 + Number(parts.find(part => part.type === 'minute')!.value);
}

/** True inside the quiet window. The window is half-open: with an 08:30 end, 08:30 is already daytime. */
export function isQuietAt(now: number, quiet: QuietHours): boolean {
  if (!quiet.enabled || !Number.isFinite(now)) return false;
  const from = clockMinutes(quiet.start), to = clockMinutes(quiet.end);
  if (from === to) return false;
  const at = minuteOfDay(now, quiet.timeZone);
  return from < to ? at >= from && at < to : at >= from || at < to;
}

const MINUTE = 60_000;

/**
 * When the quiet time around `now` ends, to the minute; null outside quiet time. The calendar is
 * asked of one minute after another: where the clocks turn back inside the night, the same hours
 * are night twice over with day between, and the night around `now` ends at the first minute of it.
 */
export function quietEndsAt(now: number, quiet: QuietHours): number | null {
  if (!isQuietAt(now, quiet)) return null;
  // No window is longer than a day; a day that an extra hour was added to ends inside twenty-six.
  const stop = now + 26 * 60 * MINUTE;
  for (let at = Math.floor(now / MINUTE) * MINUTE + MINUTE; at <= stop; at += MINUTE) {
    if (!isQuietAt(at, quiet)) return at;
  }
  return null;
}

// --- keyed merge windows ---

export const COALESCE_WINDOW_MS = 30 * MINUTE;
export const COALESCE_MERGE_MS = 10 * MINUTE;
export const COALESCE_KEEP = 8;

/** One routine push waiting for the digest that will carry it. */
export interface CoalesceEntry<T> {
  at: number;
  /** One line about it, for the digest. */
  summary: string;
  value: T;
}
/** The pushes one digest stands for: `entries` are the newest of `total`, and `leftOut` the rest, oldest first. */
export interface CoalesceFlush<T> {
  key: string;
  entries: CoalesceEntry<T>[];
  /** No line of their own in the digest, which still stands for them: they are sent, held or dropped with it. */
  leftOut: CoalesceEntry<T>[];
  total: number;
  reason: 'merge_gap' | 'window_end';
}
export interface CoalesceOptions { windowMs?: number; mergeMs?: number; keep?: number; maxKeys?: number }

interface Window<T> { closesAt: number; digestAt: number; waiting: number; entries: CoalesceEntry<T>[]; leftOut: CoalesceEntry<T>[] }

/**
 * Several routine pushes about one thing, close together, become one message. The first goes out
 * at once. Whatever follows within the merge span of the last message waits for a digest, which
 * goes once that span has passed in silence or the window closes, whichever comes first. A push
 * after such a span is a first again.
 */
export class KeyedCoalescer<T> {
  private readonly windows: Map<string, Window<T>>;
  private readonly windowMs: number;
  private readonly mergeMs: number;
  private readonly keep: number;
  private readonly maxKeys: number;
  constructor(options: CoalesceOptions = {}, pending: [string, Window<T>][] = []) {
    this.windows = new Map(pending);
    this.windowMs = options.windowMs ?? COALESCE_WINDOW_MS;
    this.mergeMs = options.mergeMs ?? COALESCE_MERGE_MS;
    this.keep = options.keep ?? COALESCE_KEEP;
    this.maxKeys = options.maxKeys ?? 64;
  }

  pendingWindows(): [string, Window<T>][] {
    return [...this.windows].filter(([, window]) => window.waiting > 0);
  }

  /** Digests whose time has come by `now`, earliest first. Each is handed out once. */
  due(now: number): CoalesceFlush<T>[] {
    const ready: Array<{ at: number; flush: CoalesceFlush<T> }> = [];
    for (const [key, window] of this.windows) {
      const { digestAt, closesAt } = window;
      if (window.waiting && now >= digestAt) ready.push({ at: digestAt, flush: this.empty(key, window, now, 'merge_gap') });
      if (now >= closesAt) {
        if (window.waiting) ready.push({ at: closesAt, flush: this.empty(key, window, now, 'window_end') });
        this.windows.delete(key);
      }
    }
    return ready.sort((a, b) => a.at - b.at || (a.flush.key < b.flush.key ? -1 : a.flush.key > b.flush.key ? 1 : 0)).map(item => item.flush);
  }

  /** Hands out everything a window waits for; from here the window counts from `now`. */
  private empty(key: string, window: Window<T>, now: number, reason: CoalesceFlush<T>['reason']): CoalesceFlush<T> {
    const flush = { key, entries: window.entries, leftOut: window.leftOut, total: window.waiting, reason };
    window.entries = []; window.leftOut = []; window.waiting = 0; window.digestAt = now + this.mergeMs;
    return flush;
  }

  /** Places one routine push: what to do with it, and any digest that fell due on the way. */
  offer(key: string, entry: CoalesceEntry<T>, now: number): { action: 'send' | 'merge'; flushes: CoalesceFlush<T>[] } {
    const before = this.windows.get(key);
    // Quiet for a whole merge span since its last message: the next push is news again, and goes out at once.
    const silent = Boolean(before && now >= before.digestAt);
    let flushes = this.due(now);
    if (silent) this.windows.delete(key);
    // Asked again: `due` may have closed the window on the way.
    const window = this.windows.get(key);
    if (!window) {
      if (this.windows.size >= this.maxKeys) {
        // An idle window is forgotten first. Where every one waits, the oldest ends now, and its digest goes with the rest.
        let idle: [string, Window<T>] | undefined, oldest: [string, Window<T>] | undefined;
        for (const entry of this.windows) {
          if (!entry[1].waiting) { idle = entry; break; }
          if (!oldest || entry[1].closesAt < oldest[1].closesAt) oldest = entry;
        }
        const gone = idle ?? oldest;
        if (gone) {
          this.windows.delete(gone[0]);
          if (!idle) flushes = [...flushes, this.empty(gone[0], gone[1], now, 'window_end')];
        }
      }
      this.windows.set(key, { closesAt: now + this.windowMs, digestAt: now + this.mergeMs, waiting: 0, entries: [], leftOut: [] });
      return { action: 'send', flushes };
    }
    window.waiting++;
    window.entries.push(entry);
    // The newest `keep` have a line in the digest; the ones before them are left out of it, not out of its account.
    if (window.entries.length > this.keep) window.leftOut.push(...window.entries.splice(0, window.entries.length - this.keep));
    return { action: 'merge', flushes };
  }

  /** Everything still waiting, as when coalescing is switched off; the windows are forgotten. */
  takeAll(): CoalesceFlush<T>[] {
    const all = [...this.windows].filter(([, window]) => window.waiting)
      .map(([key, window]) => ({ key, entries: window.entries, leftOut: window.leftOut, total: window.waiting, reason: 'window_end' as const }));
    this.windows.clear();
    return all;
  }

  /**
   * The next moment something here is due, or null when nothing is. A moment that has passed
   * already is given as it is, for as long as what it was for still waits: whoever asks is late,
   * and should ask at once. A window that closed with nothing in it has nothing left to be asked for.
   */
  nextDue(now: number): number | null {
    let next: number | null = null;
    for (const window of this.windows.values()) {
      const { closesAt, digestAt } = window;
      if (!window.waiting && closesAt <= now) continue;
      const at = window.waiting ? Math.min(digestAt, closesAt) : closesAt;
      if (next === null || at < next) next = at;
    }
    return next;
  }

  waiting(): number {
    let count = 0;
    for (const window of this.windows.values()) count += window.waiting;
    return count;
  }
}
