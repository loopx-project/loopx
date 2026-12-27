import {
  LarkEventConsumeSupervisor,
  defaultBotEventBusLeaseDir,
  detectBotEventBusConflict,
  leaseBlockingOwnerToBotConflict,
  type LarkBotEventPeer,
} from '@loopx/lark';
import {
  messageCandidates,
  source,
  summary,
  timestamp,
  withSender,
  type LarkChannel,
  type LarkChannelSettings,
  type LarkRealtimeStatus,
  type LarkSignal,
} from './lark.js';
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

interface ConsumerEntry {
  key: string;
  status: LarkRealtimeStatus;
  supervisor: LarkEventConsumeSupervisor;
}

export interface LarkEventsOptions {
  executable?: string;
  env?: NodeJS.ProcessEnv;
  /** Optional local directory for atomic cross-stack `--as bot` event-bus disk leases. */
  leaseDir?: string;
  /** Tests can advance retry deadlines without waiting ten real minutes. */
  schedule?: (callback: () => void, delayMs: number) => () => void;
  /** Active cross-stack `--as bot` event-bus peers (Core `lark-bridge` and Workbench `FeishuChat`) for preflight collision detection. */
  botPeers?: () => Promise<LarkBotEventPeer[]> | LarkBotEventPeer[];
}

/** One CLI consumer per event key shares the CLI's local bus via `LarkEventConsumeSupervisor`. */
export class LarkEvents {
  private consumers: ConsumerEntry[] = [];
  private unsubscribe?: () => void;
  private signature = '';
  private processing: Promise<unknown> = Promise.resolve();
  private readonly retiring = new Set<Promise<void>>();

  constructor(private readonly channel: LarkChannel, private readonly options: LarkEventsOptions = {}) {
    if (this.options.botPeers) {
      this.channel.setBotPeersProvider(this.options.botPeers);
    }
  }

  start(): void {
    if (this.unsubscribe) return;
    this.unsubscribe = this.channel.onSettingsChanged(() => this.configure());
    this.configure();
  }

  private configure(): void {
    const settings = this.channel.settings();
    const keys = settings.enabled ? settings.events ?? ['im.message.receive_v1'] : [];
    const signature = JSON.stringify([settings.profile ?? '', keys]);
    if (signature === this.signature) return;
    this.signature = signature;
    for (const entry of this.consumers) this.retire(entry);
    if (!keys.some((k) => k.startsWith('im.'))) this.channel.setBotConflict(null);
    this.consumers = keys.map((key) => this.createConsumer(key, settings.profile));
    this.publish();
    for (const entry of this.consumers) entry.supervisor.start();
  }

  private createConsumer(key: string, profile?: string): ConsumerEntry {
    const identity: 'bot' | 'user' = key.startsWith('im.') ? 'bot' : 'user';
    const leaseDir = this.options.leaseDir ?? defaultBotEventBusLeaseDir(this.options.env);
    const entry: ConsumerEntry = {
      key,
      status: 'connecting',
      supervisor: null as unknown as LarkEventConsumeSupervisor,
    };
    const supervisor = new LarkEventConsumeSupervisor({
      executable: this.options.executable,
      env: this.options.env,
      eventKey: key,
      identity,
      profile,
      schedule: this.options.schedule,
      beforeConnect: async () => {
        const loggedIn = await this.channel.ready();
        if (!supervisor.isRunning()) return { proceed: false, retry: false };
        if (identity === 'bot' && this.options.botPeers) {
          let peers: LarkBotEventPeer[] = [];
          try {
            peers = await this.options.botPeers();
          } catch {
            peers = [];
          }
          if (!supervisor.isRunning()) return { proceed: false, retry: false };
          const conflict = detectBotEventBusConflict({
            selfOwner: 'workbench-lark-channel',
            eventKey: key,
            identity: 'bot',
            profile: this.channel.settings().profile,
            appId: this.channel.currentAppId(),
            peers,
          });
          this.channel.setBotConflict(conflict);
          if (conflict) {
            return { proceed: false, status: 'busy-elsewhere' };
          }
        } else if (identity === 'bot') {
          this.channel.setBotConflict(null);
        }
        if (!loggedIn) {
          return { proceed: false, status: 'unavailable' };
        }
        return { proceed: true, botAppId: this.channel.currentAppId() };
      },
      ...(identity === 'bot'
        ? {
            lease: {
              leaseDir,
              ownerStack: 'workbench-daemon',
              holderId: 'workbench-lark-channel',
              onLeaseConflict: (outcome) => {
                this.channel.setBotConflict(
                  leaseBlockingOwnerToBotConflict(outcome.blocking_owner, key, 'workbench-lark-channel'),
                );
              },
            },
          }
        : {}),
      onStatusChange: (next) => {
        entry.status = next;
        this.publish();
      },
      onEvent: (value, { markLive, diagnoseErrorPayload }) => {
        const signals = eventSignals(value, key, this.channel.settings());
        // External message text must not be interpreted as a consumer diagnostic.
        if (!signals.length) {
          const err = object(value).error;
          if (err) diagnoseErrorPayload(err);
          return;
        }
        markLive();
        this.processing = this.processing
          .catch(() => undefined)
          .then(async () => {
            if (supervisor.isRunning()) await this.channel.receive(signals);
          })
          .catch(() => supervisor.reportError());
      },
    });
    entry.supervisor = supervisor;
    return entry;
  }

  private publish(): void {
    const priority: LarkRealtimeStatus[] = ['busy-elsewhere', 'console-off', 'unavailable', 'error', 'connecting', 'live'];
    this.channel.setRealtime(priority.find((s) => this.consumers.some((c) => c.status === s)) ?? 'off');
  }

  private retire(entry: ConsumerEntry): void {
    const done = entry.supervisor.stop('off').finally(() => {
      this.retiring.delete(done);
    });
    this.retiring.add(done);
  }

  async dispose(): Promise<void> {
    this.unsubscribe?.();
    this.unsubscribe = undefined;
    this.signature = '';
    for (const entry of this.consumers) this.retire(entry);
    this.consumers = [];
    this.channel.setBotConflict(null);
    this.publish();
    await Promise.all([...this.retiring]);
    await this.processing;
  }
}
