import {
  LarkEventConsumer,
  type LarkAppLeaseRegistry,
  type LarkConsumerStatus,
} from '../lark/event-bus.js';
import { DEFAULT_LARK_EVENTS, messageCandidates, source, summary, timestamp, withSender, type LarkChannel, type LarkChannelSettings, type LarkRealtimeStatus, type LarkSignal } from './lark.js';
import { resourceId, type MeetingReference } from './lark-material.js';

type ObjectValue = Record<string, any>;
const object = (v: unknown): ObjectValue => v && typeof v === 'object' && !Array.isArray(v) ? v as ObjectValue : {};

/** Only source IDs cross the boundary; callback tokens and app credentials never do. */
export function eventSignals(input: unknown, key: string, settings: LarkChannelSettings): LarkSignal[] {
  const row = object(input), header = object(row.header), event = object(row.event);
  if (key === 'im.message.receive_v1') {
    const message = Object.keys(event).length ? { ...object(event.message), sender: event.sender } : row;
    return messageCandidates([message], settings);
  }
  if (key === 'task.task.update_user_access_v2') {
    const task = Object.keys(event).length ? event : row;
    const guid = task.task_guid ?? task.guid;
    if (typeof guid !== 'string' || !guid || guid.length > 200 || /\s/.test(guid)) return [];
    // A task can change many times; its delivery ID identifies the signal, its guid the subscription.
    const s = source('lark-task', { create_time: header.create_time ?? row.timestamp }, header.event_id ?? row.event_id);
    return s ? [withSender({ summary: summary(`任务 ${guid}：${(Array.isArray(task.event_types) ? task.event_types : ['task_update']).join('、')}`),
      source: s, thread: { kind: 'lark-task', ref: guid } }, task, settings)] : [];
  }
  // Both CLI shortcuts and callback envelopes carry explicit resource identities.
  if (['vc.meeting.participant_meeting_ended_v1', 'minutes.minute.generated_v1', 'vc.note.generated_v1'].includes(key)) {
    const value = Object.keys(event).length ? event : row;
    const ended = key === 'vc.meeting.participant_meeting_ended_v1';
    const minutes = key === 'minutes.minute.generated_v1';
    const artifactSource = object(minutes ? value.minute_source : value.note_source);
    const meetingId = resourceId(value.meeting_id) ?? (artifactSource.source_type === 'meeting' ? resourceId(artifactSource.source_entity_id) : undefined);
    const calendarId = resourceId(value.calendar_event_id);
    const startedAt = timestamp(value.start_time), endedAt = timestamp(value.end_time);
    const title = summary(value.topic ?? value.title, 200);
    const fields: MeetingReference = {
      event: ended ? 'ended' : minutes ? 'minutes-generated' : 'note-generated',
      meetingId, calendarEventId: calendarId,
      ...(!ended && !minutes ? { noteId: resourceId(value.note_id), noteDocToken: resourceId(value.note_doc_token ?? value.note_token) } : {}),
      ...(minutes ? { minuteToken: resourceId(value.minute_token, 'minutes') } : {}),
      ...(title ? { title } : {}), startedAt, endedAt,
    };
    const meeting = Object.fromEntries(Object.entries(fields).filter(([, v]) => v !== undefined)) as unknown as MeetingReference;
    // An ended meeting has an actual end time, but never an invented commitment deadline.
    const s = source('lark-calendar', { create_time: ended && endedAt ? endedAt : header.create_time ?? row.timestamp }, header.event_id ?? row.event_id);
    return s ? [{ summary: summary(`${ended ? '会议结束' : minutes ? '妙记已生成' : '会议纪要已生成'}：${title || meetingId || meeting.noteId || meeting.minuteToken || s.ref}`), source: s, meeting,
      ...(calendarId ? { thread: { kind: 'lark-calendar' as const, ref: calendarId } } : {}) }] : [];
  }
  return [];
}

interface Consumer {
  key: string;
  status: LarkRealtimeStatus;
  conflictWith: string | null;
  stopped: boolean;
  client: LarkEventConsumer;
}
export interface LarkEventsOptions {
  executable?: string; env?: NodeJS.ProcessEnv;
  /** Tests can advance retry deadlines without waiting ten real minutes. */
  schedule?: (callback: () => void, delayMs: number) => () => void;
  /** Override the channel's managed profile (tests and embedded callers). */
  profile?: string;
  /** Shared same-App bot lease guard. */
  leaseRegistry?: LarkAppLeaseRegistry;
  /** Optional App ID override when the channel has not completed an auth probe. */
  appId?: string;
}

/** One CLI consumer per event key shares the CLI's local bus. No live connection during preflight. */
export class LarkEvents {
  private consumers: Consumer[] = [];
  private unsubscribe?: () => void;
  private signature = '';
  private processing: Promise<unknown> = Promise.resolve();
  private readonly retiring = new Set<Promise<void>>();
  constructor(private readonly channel: LarkChannel, private readonly options: LarkEventsOptions = {}) {}
  start(): void {
    if (this.unsubscribe) return;
    this.unsubscribe = this.channel.onSettingsChanged(() => this.configure());
    this.configure();
  }
  private configure(): void {
    const settings = this.channel.settings();
    const keys = settings.enabled ? settings.events ?? [...DEFAULT_LARK_EVENTS] : [];
    const profile = this.options.profile ?? this.channel.profile();
    const signature = JSON.stringify([profile, keys]);
    if (signature === this.signature) return;
    this.signature = signature;
    for (const consumer of this.consumers) this.stop(consumer);
    this.consumers = keys.map(key => {
      const consumer: Consumer = {
        key,
        status: 'connecting',
        conflictWith: null,
        stopped: false,
        client: undefined as unknown as LarkEventConsumer,
      };
      const identity = key.startsWith('im.') ? 'bot' as const : 'user' as const;
      consumer.client = new LarkEventConsumer({
        eventKey: key,
        identity,
        profile,
        executable: this.options.executable,
        env: this.options.env,
        schedule: this.options.schedule,
        leaseRegistry: this.options.leaseRegistry,
        // One LarkEvents instance is one logical consumer; the registry aggregates its event keys.
        owner: 'workbench-lark-events',
        prepare: async () => {
          const ready = await this.channel.ready();
          return { ready, appId: this.options.appId ?? this.channel.larkAppId() };
        },
        onStatus: (status: LarkConsumerStatus, conflictWith) => {
          if (consumer.stopped) return;
          consumer.status = status;
          consumer.conflictWith = conflictWith;
          this.publish();
        },
        onEvent: async payload => {
          if (consumer.stopped) return false;
          const signals = eventSignals(payload, key, this.channel.settings());
          if (!signals.length) return false;
          // Preserve the old cross-key serialization: router receipts and dedupe stay ordered.
          const receive = this.processing.catch(() => undefined).then(async () => {
            if (!consumer.stopped) await this.channel.receive(signals);
          });
          this.processing = receive.catch(() => undefined);
          await receive;
          return true;
        },
      });
      return consumer;
    });
    this.publish();
    for (const consumer of this.consumers) consumer.client.start();
  }
  private publish(): void {
    const priority: LarkRealtimeStatus[] = ['busy-elsewhere', 'console-off', 'unavailable', 'error', 'connecting', 'live'];
    const status = priority.find(s => this.consumers.some(c => c.status === s)) ?? 'off';
    const conflictWith = status === 'busy-elsewhere'
      ? this.consumers.find(c => c.status === 'busy-elsewhere')?.conflictWith ?? null
      : null;
    this.channel.setRealtime(status, conflictWith);
  }
  /** Sanitized per-key conflict state for diagnostics and tests; no payloads or credentials. */
  diagnostics(): Array<{ eventKey: string; identity: 'bot' | 'user'; status: LarkRealtimeStatus; conflictWith: string | null }> {
    return this.consumers.map(c => ({ eventKey: c.key, identity: c.key.startsWith('im.') ? 'bot' : 'user', status: c.status, conflictWith: c.conflictWith }));
  }
  private stop(consumer: Consumer): void {
    consumer.stopped = true;
    const stopping = consumer.client.stop();
    this.retiring.add(stopping);
    void stopping.finally(() => this.retiring.delete(stopping));
  }
  async dispose(): Promise<void> {
    this.unsubscribe?.(); this.unsubscribe = undefined; this.signature = '';
    for (const consumer of this.consumers) this.stop(consumer);
    this.consumers = []; this.publish();
    await Promise.all([...this.retiring]);
    await this.processing;
  }
}
