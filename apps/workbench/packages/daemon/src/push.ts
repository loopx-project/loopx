import { createHash, randomUUID } from 'node:crypto';
import type { StoredEvent } from './events.js';
import { HttpError } from './errors.js';
import { buildPushCard, digestColor, oneLine, redactEmails, type PushCardInput } from './feishu-card.js';
import { LarkCliTransport, normalizeLarkProfile } from './lark/cli-transport.js';
import type { OwnerCardUrlSigner } from './card-auth.js';
import { attentionOf, turnOrigin, turnOutcome } from './lifecycle.js';
import { LAST_BRIEF_KEY, type BriefKind, type PersonalBrief, type LastPersonalBrief } from './personal-brief.js';
import { DEFAULT_QUIET_HOURS, KeyedCoalescer, isClock, isQuietAt, isTimeZone, quietEndsAt, tierOf, type CoalesceFlush, type QuietHours } from './push-coalescer.js';
import type { Store } from './store.js';
import type { ThreadManager } from './threads.js';

export interface PushSettings {
  enabled: boolean;
  recipient: string;
  baseUrl: string;
  waiting: boolean;
  failure: boolean;
  notice: boolean;
  scheduled: boolean;
  /** Routine pushes that follow one another inside the merge window go out as one digest. On unless turned off. */
  coalesceEnabled?: boolean;
  /** Hours in which routine pushes wait in the held list instead of ringing. Off unless turned on. */
  quietHours?: QuietHours;
  /** Send a Feishu card where the CLI takes one, markdown only otherwise. On unless turned off. */
  cardEnabled?: boolean;
  /** Managed lark-cli profile. Empty means the CLI default; an explicit FEISHU_PROFILE environment binding may still supply one. */
  profile?: string;
}
export type PushKind = 'approval' | 'question' | 'plan' | 'failure' | 'notice' | 'scheduled' | 'confirmation' | 'test' | 'snooze' | BriefKind;
export interface PushRecord {
  key: string;
  at: string;
  kind: PushKind;
  threadId: string | null;
  title: string;
  result: 'queued' | 'sent' | 'failed' | 'dropped';
  reason: string | null;
}
/** A push that quiet hours kept back. It stays listed until cleared, also after a digest carried it. */
export interface HeldPush { key: string; at: string; kind: PushKind; threadId: string | null; title: string; summary: string; released: boolean }
/** The open ID of the person the chat will notify for this event, if known. */
export type ChatRecipient = (event: { threadId: string; turnId: string | null; news: 'waiting' | 'failure'; quiet: boolean }) => string | null;

type Resolved = PushSettings & { coalesceEnabled: boolean; quietHours: QuietHours; cardEnabled: boolean; profile: string };
type Identity = { cli: boolean; configured: boolean; appId: string; botReady: boolean; recipient: string; profile: string; reason: string | null };
/** What one message may be sent as: the card where the CLI takes it, markdown after that or instead, and the bare line after Feishu refused the content. */
interface Payload { key: string; markdown: string; bare: string; card: PushCardInput }
/** One push waiting for the digest that will carry it: routine ones that crowded together, or what quiet hours kept back. */
interface DigestRoute { recipient: string; dedupeKey: string }
interface Waiting { record: PushRecord; kind: PushKind; threadId: string | null; summary: string }
interface MergedPush extends Waiting { delivery: DigestRoute }
interface Held extends MergedPush { at: number; released: boolean }
interface Item { marks: PushRecord[]; payload: Payload; settings: Resolved; identity?: Identity; brief?: { kind: BriefKind; text: string } }
interface PendingDigests {
  windows: ReturnType<KeyedCoalescer<MergedPush>['pendingWindows']>;
  held: Held[];
  deliveries: Item[];
  hourly: number[];
}
const PENDING_DIGESTS = 'push.pendingDigests';

function byRecipient<T extends MergedPush>(items: T[], fallback: string): Map<string, T[]> {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const recipient = item.delivery.recipient || fallback;
    const group = groups.get(recipient);
    if (group) group.push(item);
    else groups.set(recipient, [item]);
  }
  return groups;
}

function digestKey(keys: string[]): string {
  return `digest-${createHash('sha1').update(keys.join('\n')).digest('hex').slice(0, 32)}`;
}
interface Options {
  executable?: string; env?: NodeJS.ProcessEnv; timeoutMs?: number; retryMs?: number; now?: () => number; chatRecipient?: ChatRecipient;
  /** Signs links for the owner-only direct-message recipient. */
  signOwnerUrl?: OwnerCardUrlSigner;
  /** Calls `fire` after `ms` and returns what cancels it; the daemon's timer unless a test brings its own. */
  timer?: (fire: () => void, ms: number) => () => void;
}

const defaults: PushSettings = { enabled: false, recipient: '', baseUrl: '', waiting: true, failure: true, notice: true, scheduled: false };
const labels: Record<PushKind, string> = { approval: '等你批准', question: '等你回答', plan: '计划待确认', failure: '一轮失败', notice: '通知你', scheduled: '定时任务完成', confirmation: '待你确认', test: '测试推送', snooze: '稍后提醒到了', morning: '早报', evening: '晚报' };
const HOURLY_LIMIT = 30, HELD_KEEP = 50;
/** Feishu takes an idempotency key of fifty characters at most. */
const KEY_CHARS = 50;
/** A longer key, a snooze wake's for one, is named by a digest of itself: short enough, and the same every time. */
function wireKey(key: string): string {
  return key.length <= KEY_CHARS ? key : `k-${createHash('sha256').update(key).digest('hex').slice(0, KEY_CHARS - 2)}`;
}

/** A quiet-hours change edits what is saved, part by part; each part is checked on its own. */
function quietHoursOf(input: unknown, saved?: QuietHours): QuietHours {
  if (!input || typeof input !== 'object' || Array.isArray(input)) throw new HttpError(400, 'quietHours must be an object');
  const next: QuietHours = { ...DEFAULT_QUIET_HOURS, ...saved };
  const change = input as Record<string, unknown>;
  for (const key of ['enabled', 'allowP0'] as const) {
    const value = change[key];
    if (value === undefined) continue;
    if (typeof value !== 'boolean') throw new HttpError(400, `quietHours.${key} must be a boolean`);
    next[key] = value;
  }
  for (const key of ['start', 'end'] as const) {
    const value = change[key];
    if (value === undefined) continue;
    if (!isClock(value)) throw new HttpError(400, `quietHours.${key} must be HH:mm, from 00:00 to 23:59`);
    next[key] = value;
  }
  if (change.timeZone !== undefined) {
    const zone = change.timeZone;
    if (typeof zone !== 'string' || zone.length > 100 || (zone !== '' && !isTimeZone(zone))) throw new HttpError(400, 'quietHours.timeZone must be a known time zone');
    if (zone) next.timeZone = zone; else delete next.timeZone;
  }
  if (next.start === next.end) throw new HttpError(400, 'quietHours start and end must differ');
  return next;
}

/** Startup resumes accepted digests. Only live events create new pushes. */
export class PushService {
  private readonly off: () => void;
  private readonly waits = new Map<string, Set<string>>();
  private readonly notices = new Map<string, number>();
  private hourly: number[] = [];
  private readonly records: PushRecord[] = [];
  private readonly queue: Item[] = [];
  private readonly coalescer: KeyedCoalescer<MergedPush>;
  private readonly deliveries = new Map<string, Item>();
  private hasPersistedDigests: boolean;
  private readonly held: Held[] = [];
  private signedInRecipient = '';
  private recipientLookup?: Promise<Identity>;
  private readonly routingChecks = new Map<string, Promise<void>>();
  /** The events this push stood back for because the Feishu chat was to say them. */
  private readonly stoodBack = new Set<string>();
  /** Pushes that limits took. One the Feishu chat said instead, or the person cleared, is not among them. */
  private dropped = 0;
  private cardSupport: { at: number; ok: boolean; profile: string } | null = null;
  private readonly transport: LarkCliTransport;
  private cancelTimer: (() => void) | null = null;
  private working = false;
  private draining: Promise<void> = Promise.resolve();
  private stopped = false;
  private readonly abort = new AbortController();
  constructor(private readonly store: Store, private readonly manager: ThreadManager,
    private readonly options: Options = {}) {
    this.transport = new LarkCliTransport({
      executable: options.executable,
      env: options.env,
      timeoutMs: options.timeoutMs ?? 15_000,
      maxBuffer: 256 * 1024,
    });
    const pending = store.hubSetting<PendingDigests | null>(PENDING_DIGESTS, null);
    this.hasPersistedDigests = pending !== null;
    this.coalescer = new KeyedCoalescer({}, pending?.windows);
    this.off = manager.subscribe(e => this.onEvent(e));
    if (pending) {
      this.hourly = pending.hourly;
      this.held.push(...pending.held);
      for (const item of pending.deliveries) {
        this.deliveries.set(item.payload.key, item);
        this.queue.push(item);
      }
      const records = [
        ...pending.windows.flatMap(([, window]) => [...window.leftOut, ...window.entries].map(entry => entry.value.record)),
        ...pending.held.map(item => item.record),
        ...pending.deliveries.flatMap(item => item.marks),
      ];
      this.records.push(...records.sort((a, b) => b.at.localeCompare(a.at)).slice(0, 20));
      if (!this.settings().recipient) {
        for (const [, window] of pending.windows) {
          for (const entry of [...window.leftOut, ...window.entries]) {
            if (!entry.value.delivery.recipient) this.bindSignedInRecipient(entry.value);
          }
        }
        for (const item of this.held) {
          if (!item.delivery.recipient) this.bindSignedInRecipient(item);
        }
      }
      void this.settle();
    }
  }
  private now() { return this.options.now?.() ?? Date.now(); }
  private settings(): PushSettings { return this.store.hubSetting('push', defaults); }
  /** Explicit settings win; FEISHU_PROFILE is only an intentional environment-level binding. */
  private effectiveProfile(settings: PushSettings): string {
    if (settings.profile) return normalizeLarkProfile(settings.profile);
    const env = this.options.env ?? process.env;
    try { return normalizeLarkProfile(env.FEISHU_PROFILE || ''); } catch { return ''; }
  }
  /** The settings as they are used, every optional part filled in. */
  private view(): Resolved {
    const saved = this.settings();
    return { ...saved, profile: this.effectiveProfile(saved), coalesceEnabled: saved.coalesceEnabled !== false, quietHours: { ...DEFAULT_QUIET_HOURS, ...saved.quietHours }, cardEnabled: saved.cardEnabled !== false };
  }
  private clock(now: number) { return new Date(now).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }); }
  private quiet(now: number, settings: Resolved, urgent: boolean): boolean {
    return isQuietAt(now, settings.quietHours) && (!urgent || settings.quietHours.allowP0 === false);
  }
  /** Effective managed profile binding for sanitized diagnostics; never invokes the CLI. */
  profile(): string { return this.effectiveProfile(this.settings()); }
  async getSettings(): Promise<PushSettings> {
    const settings = this.view();
    return settings.recipient ? settings : { ...settings, recipient: (await this.identity()).recipient };
  }
  putSettings(input: Record<string, unknown>): PushSettings {
    const next = { ...this.settings() };
    for (const key of ['enabled', 'waiting', 'failure', 'notice', 'scheduled', 'coalesceEnabled', 'cardEnabled'] as const) {
      if (input[key] !== undefined) {
        if (typeof input[key] !== 'boolean') throw new HttpError(400, `${key} must be a boolean`);
        next[key] = input[key];
      }
    }
    for (const key of ['recipient', 'baseUrl'] as const) {
      if (input[key] !== undefined) {
        if (typeof input[key] !== 'string' || input[key].length > 2000) throw new HttpError(400, `${key} must be a string`);
        next[key] = input[key].trim();
      }
    }
    if (input.profile !== undefined && typeof input.profile !== 'string') throw new HttpError(400, 'invalid profile');
    try {
      // An omitted profile preserves the saved binding; an empty string explicitly selects the CLI default.
      next.profile = normalizeLarkProfile(input.profile !== undefined ? input.profile : next.profile);
    } catch {
      throw new HttpError(400, 'invalid profile');
    }
    if (input.quietHours !== undefined) next.quietHours = quietHoursOf(input.quietHours, next.quietHours);
    if (next.recipient && !/^[\w-]+$/.test(next.recipient)) throw new HttpError(400, 'invalid recipient');
    if (next.baseUrl) {
      let url: URL;
      try { url = new URL(next.baseUrl); } catch { throw new HttpError(400, 'invalid LoopX address'); }
      if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) throw new HttpError(400, 'LoopX address must be an HTTP(S) address without credentials, query or hash');
      next.baseUrl = url.href.replace(/\/$/, '');
    }
    this.store.saveHubSetting('push', next);
    void this.settle();
    // What was saved, as it is used: the parts it left out are filled in, the same as a read gives.
    return this.view();
  }
  private run(args: readonly string[], input = '', profile?: string): Promise<string> {
    return this.transport.exec(args, {
      input,
      profile: profile ?? this.effectiveProfile(this.settings()),
      signal: this.abort.signal,
    });
  }
  async identity(profile = this.effectiveProfile(this.settings())): Promise<Identity> {
    try {
      // Push historically probed on demand; bypass the shared status cache so a changed login is visible immediately.
      const value = await this.transport.readIdentity({
        profile,
        signal: this.abort.signal,
        bypassCache: true,
      });
      this.signedInRecipient = value.userOpenId;
      return {
        cli: value.cli,
        configured: value.configured,
        appId: value.appId,
        botReady: value.botReady,
        recipient: value.userOpenId,
        profile: value.profile,
        reason: value.reason,
      };
    } catch (error) {
      const reason = error instanceof Error && error.message === 'invalid_lark_profile' ? 'invalid_lark_profile' : 'cli_failed';
      return { cli: true, configured: false, appId: '', botReady: false, recipient: '', profile, reason };
    }
  }
  /** Whether this lark-cli takes a card, asked of its help text and never of a real send. A no is asked again later: the CLI may be installed or updated. */
  private async cards(profile: string): Promise<boolean> {
    const now = this.now();
    if (this.cardSupport && this.cardSupport.profile === profile && (this.cardSupport.ok || now - this.cardSupport.at < 600_000)) return this.cardSupport.ok;
    let ok = false;
    try { const help = await this.run(['help', 'im', '+messages-send'], '', profile); ok = help.includes('--content') && help.includes('interactive'); } catch { ok = false; }
    this.cardSupport = { at: now, ok, profile };
    return ok;
  }
  async status(summary = false) { return { ...await this.identity(), records: (summary ? this.records.slice(0, 1) : this.records).map(r => ({ ...r })), dropped: this.dropped }; }

  /** What quiet hours kept back, newest first. */
  listHeld(): { held: HeldPush[]; count: number } {
    const held = this.held.slice().reverse().map(({ record, kind, threadId, summary, at, released }) => ({ key: record.key, at: new Date(at).toISOString(), kind, threadId, title: record.title, summary, released }));
    return { held, count: held.length };
  }
  /** Forgets the held list. What was still waiting there is not sent after all. */
  clearHeld(): { held: HeldPush[]; count: number } {
    for (const item of this.held) if (!item.released) { item.record.result = 'dropped'; item.record.reason = 'held_cleared'; }
    this.held.length = 0;
    this.dispatch();
    return { held: [], count: 0 };
  }

  test(): PushRecord { return this.enqueue('test', null, randomUUID()); }

  /** A snooze the person set has run out: they asked to be reminded, so the master switch is the only gate. */
  snoozeWake(threadId: string, wokeFrom: string): PushRecord | null {
    if (this.stopped || !this.settings().enabled) return null;
    return this.enqueue('snooze', threadId, `${threadId}:snooze:${wokeFrom}`);
  }

  /** A deterministic digest is a hub message, not an agent notice. Respect the push master switch. */
  brief(kind: BriefKind, brief: PersonalBrief, key: string): PushRecord | null {
    if (this.stopped || !this.settings().enabled) return null;
    return this.enqueue(kind, null, key, undefined, brief);
  }

  /** Sends what its time has come for, and resolves once nothing is left in the queue. */
  async settle(): Promise<void> {
    if (this.routingChecks.size) await Promise.all(this.routingChecks.values());
    if (this.stopped) return;
    const now = this.now(), settings = this.view();
    for (const flush of settings.coalesceEnabled ? this.coalescer.due(now) : this.coalescer.takeAll()) this.release(flush);
    // The night over, everything it kept back goes out together, whatever was set to pass since.
    // Released is what a digest took. What a limit took instead is dropped, and leaves the list as one cleared does.
    const waiting = this.held.filter(item => !item.released);
    if (waiting.length && !isQuietAt(now, settings.quietHours)) {
      for (const [recipient, group] of byRecipient(waiting, settings.recipient)) {
        const dedupeKey = group.length === 1 ? group[0].delivery.dedupeKey : undefined;
        if (this.digest(group, group.length, 'held', recipient, [], dedupeKey)) for (const item of group) item.released = true;
        else for (const item of group) this.held.splice(this.held.indexOf(item), 1);
      }
    }
    this.dispatch();
    while (!this.stopped && (this.queue.length || this.working)) await this.drain();
  }

  /** The Feishu chat was to announce this event itself and could not: the push says it after all. */
  async coverFailed(ev: StoredEvent): Promise<void> {
    // A chat reply can fail before the implicit push recipient has been resolved.
    const key = `${ev.threadId}:${ev.seq}`;
    const check = this.routingChecks.get(key);
    if (check) await check;
    if (this.stopped || !ev.threadId) return;
    // Only what this push stood back for comes here. A push that went out is not said twice, whatever became of the chat's own attempt.
    if (!this.stoodBack.delete(key)) return;
    const waiting = ev.type === 'approval.request' || ev.type === 'input.request';
    // A wait settled in the meantime, or whose turn moved on, is no longer news.
    if (waiting ? !this.waits.get(ev.threadId)?.has(String(ev.data.approvalId ?? ev.data.inputId)) : turnOutcome(ev)?.outcome !== 'error') return;
    this.onEvent(ev, true);
  }

  private onEvent(ev: StoredEvent, again = false): void {
    if (!ev.threadId || this.stopped) return;
    const end = turnOutcome(ev);
    // Heard once, a turn that starts or ends clears what the thread waited for. Heard again for the chat, long after,
    // it is the news of a turn that is over: a newer one may be waiting, and keeps what is its own.
    if (!again && (end || ev.type === 'turn.started')) this.waits.delete(ev.threadId);
    if (ev.type === 'approval.resolved' || ev.type === 'input.resolved') {
      this.waits.get(ev.threadId)?.delete(String(ev.data.approvalId ?? ev.data.inputId));
      return;
    }
    if (!end && !['approval.request', 'input.request', 'agent.notice'].includes(ev.type)) return;
    const started = ev.turnId ? this.store.listEventsOfType(ev.threadId, 'turn.started').find(e => e.turnId === ev.turnId) : undefined;
    // A background question (askOnce) has nobody to answer it and the manager cancels it, so its
    // approvals, notices and failures are not news. Follow-ups on an archived thread still are.
    if (started?.data.background) return;
    // A proactive run surfaces on the desk, not on the phone: its notices and routine
    // completions never push. A failure still does — that is worth hearing about.
    const proactive = started?.data.proactive === true || ev.data.proactive === true;
    const origin = turnOrigin(started ?? { data: ev.data });
    if (ev.data.silent === true) return;
    if (origin.imported || origin.fromTerminal || origin.control || ev.data.imported || ev.data.fromTerminal || end?.imported || end?.fromTerminal) return;
    const settings = this.settings();
    if (!settings.enabled) return;
    let kind: PushKind | undefined, news: 'waiting' | 'failure' | undefined;
    if (ev.type === 'approval.request' || ev.type === 'input.request') {
      const pending = this.waits.get(ev.threadId) ?? new Set<string>();
      const already = pending.size > 0;
      pending.add(String(ev.data.approvalId ?? ev.data.inputId));
      this.waits.set(ev.threadId, pending);
      // One push while the thread waits. A second pass is the chat that was to say it failing to.
      if ((already && !again) || !settings.waiting) return;
      // Approval requests are broadcast before the manager installs its pending approval.
      const attention = attentionOf({ waiting: true, waitingReason: ev.type === 'approval.request' ? 'approval' : ev.data.kind === 'plan' ? 'plan' : 'question', unread: false, status: 'running' });
      kind = attention!.kind as 'approval' | 'question' | 'plan'; news = 'waiting';
    } else if (end?.outcome === 'error' && settings.failure && origin.initiator !== 'coordination') { kind = 'failure'; news = 'failure'; }
    else if (!proactive && end?.outcome === 'ok' && started?.data.review !== true && ev.data.quiet !== true && settings.scheduled && origin.initiator === 'schedule') kind = 'scheduled';
    else if (ev.type === 'agent.notice' && settings.notice && !proactive) kind = ev.data.confirmation ? 'confirmation' : 'notice';
    // A snoozed thread asked not to be heard from until it wakes; a failure still is worth hearing.
    if (kind && kind !== 'failure') {
      const snoozed = this.store.getThread(ev.threadId)?.snoozedUntil;
      if (snoozed && Date.parse(snoozed) > this.now()) return;
    }
    if (!kind) return;
    const threadId = ev.threadId, key = `${threadId}:${ev.seq}`;
    const chatRecipient = !again && news ? this.options.chatRecipient?.({ threadId, turnId: ev.turnId, news, quiet: Boolean(ev.data.quiet) }) : null;
    const notice = kind === 'notice' || kind === 'confirmation' ? String(ev.data.text ?? '') : undefined;
    this.enqueue(kind, threadId, again ? `${key}:again` : key, notice, undefined, chatRecipient);
  }
  private record(kind: PushKind, threadId: string | null, key: string, brief?: PersonalBrief): PushRecord {
    const record: PushRecord = { key, at: new Date(this.now()).toISOString(), kind, threadId, title: brief?.title ?? (threadId ? this.store.getThread(threadId)?.title : undefined) ?? 'LoopX', result: 'queued', reason: null };
    this.records.unshift(record); this.records.splice(20);
    return record;
  }
  private enqueue(kind: PushKind, threadId: string | null, key: string, notice?: string, brief?: PersonalBrief, chatRecipient?: string | null): PushRecord {
    const settings = this.view();
    const record = this.record(kind, threadId, key, brief);
    const route = (identity?: Identity) => {
      if (this.stopped) return;
      if (chatRecipient && chatRecipient === (settings.recipient || identity?.recipient)) {
        record.result = 'dropped'; record.reason = 'covered_by_feishu_chat';
        this.stoodBack.add(key);
        if (this.stoodBack.size > 500) this.stoodBack.delete(this.stoodBack.values().next().value!);
      } else {
        this.schedule(record, settings, notice, brief, identity);
      }
    };
    if (chatRecipient && !settings.recipient) {
      const check = this.identity().then(route).finally(() => this.routingChecks.delete(key));
      this.routingChecks.set(key, check);
    } else route();
    return record;
  }
  private schedule(record: PushRecord, settings: Resolved, notice?: string, brief?: PersonalBrief, identity?: Identity): void {
    const { kind, threadId } = record;
    const now = this.now();
    for (const [id, at] of this.notices) if (now - at >= 60000) this.notices.delete(id);
    this.pruneHourly(now);
    const last = threadId ? this.notices.get(threadId) : undefined;
    const urgent = tierOf(kind) === 'p0';
    // Only a routine push gives way to a limit. An urgent one is never dropped for one.
    const limit = !urgent ? kind === 'notice' && last !== undefined && now - last < 60000 ? 'notice_rate_limit' : this.hourly.length >= HOURLY_LIMIT ? 'hourly_rate_limit' : null : null;
    if (limit) {
      record.result = 'dropped'; record.reason = limit; this.dropped++;
      console.warn(`[push] ${limit}`);
      return;
    }
    const time = this.clock(now);
    const firstLine = (kind === 'notice' || kind === 'confirmation') && notice !== undefined ? notice.split('\n')[0] : '';
    const item: Waiting = { record, kind, threadId, summary: redactEmails(oneLine(`${time} ${labels[kind]} · ${record.title}${firstLine ? `：${firstLine}` : ''}`)) };
    // A notice counts from here, whether it goes out now, waits for a digest or for the night: a minute of quiet is not got around by either.
    if (kind === 'notice' && threadId) this.notices.set(threadId, now);
    const recipient = settings.recipient || identity?.recipient || '';
    if (this.quiet(now, settings, urgent)) {
      const value: MergedPush = { ...item, delivery: { recipient: recipient || this.signedInRecipient, dedupeKey: digestKey([record.key]) } };
      const held = this.hold(value);
      if (!recipient) this.bindSignedInRecipient(held);
      this.dispatch();
      return;
    }
    if (!urgent && settings.coalesceEnabled) {
      const bucket = kind === 'scheduled' ? 'scheduled' : threadId ? `thread:${threadId}` : null;
      if (bucket) {
        const value: MergedPush = { ...item, delivery: { recipient: recipient || this.signedInRecipient, dedupeKey: digestKey([record.key]) } };
        const { action, flushes } = this.coalescer.offer(JSON.stringify([recipient, bucket]), { at: now, summary: item.summary, value }, now);
        for (const flush of flushes) this.release(flush);
        if (action === 'merge') {
          record.reason = 'coalesced';
          if (!recipient) this.bindSignedInRecipient(value);
          this.dispatch();
          return;
        }
      }
    }
    this.hourly.push(now);
    this.queue.push({ marks: [record], payload: this.payload(record, kind, threadId, notice, brief, settings, time), settings, identity, ...(brief ? { brief: { kind: kind as BriefKind, text: `${brief.title}\n${brief.text}` } } : {}) });
    this.dispatch();
  }
  /** Persist the selected account while the digest waits, even if the login changes before release. */
  private bindSignedInRecipient(item: MergedPush): void {
    const lookup = this.recipientLookup ??= this.identity().finally(() => { this.recipientLookup = undefined; });
    const check = lookup.then(({ recipient }) => {
      if (this.stopped || !recipient || item.delivery.recipient === recipient) return;
      item.delivery.recipient = recipient;
      this.savePending();
    }).finally(() => this.routingChecks.delete(item.record.key));
    this.routingChecks.set(item.record.key, check);
  }
  private payload(record: PushRecord, kind: PushKind, threadId: string | null, notice: string | undefined, brief: PersonalBrief | undefined, settings: Resolved, time: string): Payload {
    const unsignedLink = brief ? (settings.baseUrl ? `${settings.baseUrl}/#/desk` : '')
      : settings.baseUrl && threadId ? `${settings.baseUrl}/#/thread/${encodeURIComponent(threadId)}` : '';
    const link = unsignedLink && settings.baseUrl
      ? this.options.signOwnerUrl?.(unsignedLink, settings.baseUrl) ?? unsignedLink
      : '';
    const open = (url: string) => url ? `打开：${url}` : '';
    const who = threadId ? this.store.getThread(threadId)?.agent ?? 'LoopX' : 'LoopX';
    const markdown = brief
      ? [`[LoopX] ${brief.title}`, brief.text, open(link)].filter(Boolean).join('\n')
      : [`[LoopX] ${labels[kind]} · ${record.title}`, `${who} · ${time}`, ...(notice !== undefined ? [`来自 agent：${notice}`] : []), open(link)].filter(Boolean).join('\n');
    // None of the person's own words in it, for when Feishu has refused the content once already.
    const bare = [`[LoopX] ${labels[kind]}`, link ? `打开：${link}` : '请打开 LoopX 查看。'].join('\n');
    const card: PushCardInput = brief
      ? { kind: kind as BriefKind, tag: labels[kind], title: brief.title, text: brief.text, url: link || undefined }
      : { kind, tag: labels[kind], title: record.title, subtitle: `${who} · ${time}`, ...(notice !== undefined ? { text: notice } : {}), url: link || undefined };
    return { key: record.key, markdown: redactEmails(markdown), bare: redactEmails(bare), card };
  }
  /** The digest of one merge window: its newest pushes have a line, the earliest are counted, and it stands for all of them. */
  private release(flush: CoalesceFlush<MergedPush>): void {
    const all = [...flush.leftOut, ...flush.entries].map(entry => entry.value);
    for (const [recipient, group] of byRecipient(all, '')) {
      const firstVisible = Math.max(0, group.length - flush.entries.length);
      this.digest(group.slice(firstVisible), group.length, 'merged', recipient, group.slice(0, firstVisible), group[0].delivery.dedupeKey);
    }
  }
  /**
   * One message for several pushes, each of which has waited: routine ones that crowded together, or
   * what quiet hours kept back. `counted` are those it counts without a line of their own. True once
   * the message is queued; false when it is not to be, every push of it dropped or held instead.
   */
  private digest(items: MergedPush[], total: number, source: 'merged' | 'held', recipient: string, counted: MergedPush[] = [], dedupeKey?: string): boolean {
    if (!items.length) return false;
    const all = [...counted, ...items], marks = all.map(item => item.record), now = this.now(), settings = this.view();
    const urgent = all.some(item => tierOf(item.kind) === 'p0');
    if (!settings.enabled) { this.finish(marks, 'dropped', 'push_disabled'); return false; }
    // A digest is one routine message. One that speaks for a night's urgent pushes is not held back again.
    this.pruneHourly(now);
    if (!urgent && this.hourly.length >= HOURLY_LIMIT) { this.dropped += marks.length; this.finish(marks, 'dropped', 'hourly_rate_limit'); return false; }
    if (isQuietAt(now, settings.quietHours)) { for (const item of all) this.hold(item); return false; }
    this.hourly.push(now);
    const threadId = items[0].threadId;
    const oneThread = items.every(item => item.threadId === threadId);
    const unsignedLink = !settings.baseUrl ? '' : oneThread && threadId ? `${settings.baseUrl}/#/thread/${encodeURIComponent(threadId)}` : `${settings.baseUrl}/#/desk`;
    const link = unsignedLink && settings.baseUrl
      ? this.options.signOwnerUrl?.(unsignedLink, settings.baseUrl) ?? unsignedLink
      : '';
    const left = total - items.length;
    const title = source === 'held' ? '免打扰期间暂存' : '通知汇总';
    const bare = [`[LoopX] ${title} · ${total} 条`, link ? `打开：${link}` : '请打开 LoopX 查看。'].join('\n');
    const markdown = [`[LoopX] ${title} · ${total} 条`, ...items.map(item => item.summary), ...(left > 0 ? [`另有 ${left} 条`] : []), ...(link ? [`打开：${link}`] : [])].join('\n');
    const card: PushCardInput = {
      kind: 'digest', tag: title, color: digestColor(items.map(item => item.kind)), title: `${total} 条通知`,
      lines: items.map(item => item.summary), omitted: left > 0 ? left : undefined, url: link || undefined,
    };
    // Short, and unique to this set of pushes: a retry cannot post the same digest twice.
    const key = dedupeKey ?? digestKey(marks.map(record => record.key));
    const message = { marks, settings: { ...settings, recipient }, payload: { key, markdown: redactEmails(markdown), bare: redactEmails(bare), card } };
    this.deliveries.set(key, message);
    this.queue.push(message);
    return true;
  }
  private finish(marks: PushRecord[], result: PushRecord['result'], reason: string): void {
    for (const record of marks) { record.result = result; record.reason = reason; }
  }
  /** Forgets the sends of more than an hour ago: the limit is on what went out this hour, not on what once did. */
  private pruneHourly(now: number): void { this.hourly = this.hourly.filter(t => now - t < 3_600_000); }
  private hold(item: MergedPush): Held {
    item.record.result = 'queued'; item.record.reason = 'held_quiet_hours';
    const held: Held = { ...item, at: this.now(), released: false };
    this.held.push(held);
    // The list is fifty long. A push a digest already carried makes room first, then the oldest
    // routine one; an urgent one only when there is nothing else.
    while (this.held.length > HELD_KEEP) {
      let index = this.held.findIndex(held => held.released);
      if (index === -1) index = this.held.findIndex(held => tierOf(held.kind) === 'p1');
      const gone = this.held.splice(Math.max(index, 0), 1)[0];
      if (!gone.released) { gone.record.result = 'dropped'; gone.record.reason = 'held_overflow'; this.dropped++; }
    }
    return held;
  }
  /** Replace the pending windows, quiet holds and in-flight digests in one SQLite statement. */
  private savePending(): void {
    const windows = this.coalescer.pendingWindows();
    const held = this.held.filter(item => !item.released);
    if (windows.length || held.length || this.deliveries.size) {
      const pending: PendingDigests = { windows, held, deliveries: [...this.deliveries.values()], hourly: this.hourly.slice(-HOURLY_LIMIT) };
      this.store.saveHubSetting(PENDING_DIGESTS, pending);
      this.hasPersistedDigests = true;
    } else if (this.hasPersistedDigests) {
      this.store.deleteHubSetting(PENDING_DIGESTS);
      this.hasPersistedDigests = false;
    }
  }
  /** Commit a complete queue transition before sending or arming the next deadline. */
  private dispatch(): void {
    this.cancelTimer?.();
    this.cancelTimer = null;
    if (this.stopped) return;
    this.savePending();
    if (this.queue.length) void this.drain();
    const now = this.now(), settings = this.view();
    let at = settings.coalesceEnabled ? this.coalescer.nextDue(now) : null;
    if (this.held.some(item => !item.released)) {
      at = Math.min(at ?? Infinity, isQuietAt(now, settings.quietHours) ? quietEndsAt(now, settings.quietHours) ?? Infinity : now);
    }
    if (at === null || !Number.isFinite(at)) return;
    this.cancelTimer = (this.options.timer ?? ((fire, ms) => { const timer = setTimeout(fire, ms); timer.unref(); return () => clearTimeout(timer); }))(
      () => { this.cancelTimer = null; void this.settle(); }, Math.min(Math.max(at - now, 0), 2 ** 31 - 1));
  }
  /** Runs the queue until it is empty; a call while it is running joins that run. */
  private drain(): Promise<void> {
    if (this.stopped) return Promise.resolve();
    if (this.working) return this.draining;
    this.draining = this.pump();
    return this.draining;
  }
  private async pump(): Promise<void> {
    // Cleared the moment the loop is out, in the same tick: a push queued right behind is not left waiting.
    this.working = true;
    try {
      while (this.queue.length && !this.stopped) {
        const item = this.queue.shift()!;
        const mark = (result: PushRecord['result'], reason: string | null) => {
          for (const record of item.marks) { record.result = result; record.reason = reason; }
          if (!this.stopped && result !== 'queued' && this.deliveries.delete(item.payload.key)) this.savePending();
        };
        const isTest = item.marks.length > 0 && item.marks.every(record => record.kind === 'test');
        if (!isTest && !this.settings().enabled) { mark('dropped', 'push_disabled'); continue; }
        const itemProfile = this.effectiveProfile(item.settings);
        const identity = item.identity ?? await this.identity(itemProfile);
        if (this.stopped) return;
        if (!isTest && !this.settings().enabled) { mark('dropped', 'push_disabled'); continue; }
        const recipient = item.settings.recipient || identity.recipient;
        if (!identity.botReady || !recipient) { mark('failed', identity.reason ?? 'recipient_missing'); continue; }
        // Pin the resolved default recipient before an attempt with an uncertain remote outcome.
        if (this.deliveries.has(item.payload.key) && !item.settings.recipient) {
          item.settings.recipient = recipient;
          this.savePending();
        }
        // The card first where the CLI takes it, then markdown. The bare line is the last try once Feishu refused the content:
        // said by its code, or guessed at once two tries failed that were neither a timeout nor a missing CLI. Those two are
        // not the content's doing, and are retried as they were, whole.
        const plan: Array<'card' | 'markdown' | 'bare'> = item.settings.cardEnabled && await this.cards(itemProfile) ? ['card', 'markdown'] : ['markdown'];
        let faults = 0;
        for (let attempt = 0; attempt < 3 && !this.stopped; attempt++) {
          if (!isTest && !this.settings().enabled) { mark('dropped', 'push_disabled'); break; }
          const step = plan[Math.min(attempt, plan.length - 1)];
          try {
            await this.deliver(recipient, item.payload, step, itemProfile);
            if (item.brief) {
              const last = this.store.hubSetting<Partial<Record<BriefKind, LastPersonalBrief>>>(LAST_BRIEF_KEY, {});
              this.store.saveHubSetting(LAST_BRIEF_KEY, { ...last, [item.brief.kind]: { text: item.brief.text, sentAt: new Date(this.now()).toISOString() } });
            }
            mark('sent', null);
            break;
          } catch (e) {
            const reason = (e as Error).message;
            if (reason !== 'timeout' && reason !== 'cli_missing') faults++;
            if ((reason === 'content_rejected' || faults >= 2) && !plan.includes('bare')) plan.push('bare');
            mark(attempt === 2 ? 'failed' : 'queued', reason);
            if (attempt < 2) await this.pause(attempt);
          }
        }
      }
    } finally { this.working = false; }
  }
  private pause(attempt: number): Promise<void> {
    return new Promise<void>(resolve => {
      const done = () => { clearTimeout(timer); this.abort.signal.removeEventListener('abort', done); resolve(); };
      const timer = setTimeout(done, (this.options.retryMs ?? 1000) * (attempt + 1));
      if (this.stopped) done(); else this.abort.signal.addEventListener('abort', done, { once: true });
    });
  }
  private deliver(recipient: string, payload: Payload, step: 'card' | 'markdown' | 'bare', profile: string): Promise<string> {
    const key = ['--idempotency-key', wireKey(payload.key)];
    if (step === 'card') return this.run(['im', '+messages-send', '--as', 'bot', '--user-id', recipient, '--content', JSON.stringify(buildPushCard(payload.card).card), '--msg-type', 'interactive', ...key], '', profile);
    return this.run(['im', '+messages-send', '--as', 'bot', '--user-id', recipient, '--markdown', '-', ...key], step === 'bare' ? payload.bare : payload.markdown, profile);
  }
  dispose() {
    this.stopped = true; this.off(); this.queue.length = 0;
    this.cancelTimer?.();
    this.abort.abort();
  }
}
