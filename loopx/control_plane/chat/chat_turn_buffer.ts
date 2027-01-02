import { randomUUID } from "node:crypto";
import { EffectRuntimeLockTimeoutError } from "../effect_runtime_errors.ts";
import type { JsonObject } from "../effect_program.ts";
import { requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { appendEventsBatch } from "./chat_event_store.ts";
import { updateSession } from "./chat_session_store.ts";
import { CHAT_EVENT_SCHEMA_VERSION, isRecord, nodeErrCode, throwChatValueError, utcNowIso } from "./chat_store_io.ts";
import { loadTurn, updateTurn } from "./chat_turn_store.ts";

export const DEFAULT_EVENT_FLUSH_INTERVAL_MS = 50;
export const DEFAULT_METADATA_CHECKPOINT_INTERVAL_MS = 500;

interface PendingBufferedEvent {
  readonly event: JsonObject;
  readonly appendId: string;
}

export interface TurnEventBufferOptions {
  readonly runtimeRoot: string;
  readonly sessionId: string;
  readonly turnId: string;
  readonly eventFlushIntervalMs?: number;
  readonly metadataCheckpointIntervalMs?: number;
  readonly clock?: () => number;
}

/** One progress projection for local and bridged streams. Only the start
 * event can bind identity. A late snapshot cannot restart a stopped Turn. */
export async function checkpointTurnProgress(params: JsonObject): Promise<JsonObject> {
  const { runtime_root, session_id, turn_id, held_locks } = params;
  const progress = requireJsonObject(params.progress, "progress");
  const last_activity_at = requireNonEmptyString(progress.last_activity_at, "last_activity_at");
  const { first_event_at, delta_count } = progress;
  const starting = Object.hasOwn(progress, "upstream_turn_id");
  const initial = progress.initial_start === true;
  const binding: JsonObject = starting ? { upstream_turn_id: progress.upstream_turn_id } : {};
  if (Object.hasOwn(progress, "_managed_subscription_slot")) {
    if (!starting) throwChatValueError("invalid managed subscription start observation");
    binding._managed_subscription_slot = progress._managed_subscription_slot;
  }
  if ((Object.hasOwn(progress, "initial_start") && typeof progress.initial_start !== "boolean") ||
      (initial && (!starting || !progress.upstream_turn_id))) {
    throwChatValueError("invalid initial Turn binding");
  }
  if (typeof params.force !== "boolean" || typeof delta_count !== "number" || !Number.isSafeInteger(delta_count) || delta_count < 0 ||
      (first_event_at != null && typeof first_event_at !== "string") ||
      (starting && (!params.force || (progress.upstream_turn_id !== null && typeof progress.upstream_turn_id !== "string")))) {
    throwChatValueError("invalid Turn progress checkpoint");
  }
  const target = { runtime_root, session_id, held_locks };
  // Optional progress must never queue behind a live owner. A busy lock
  // defers the snapshot, while the caller still flushes the event journal.
  const timeoutMs = params.force ? undefined : 0;
  try {
    const { turn } = await updateTurn({
      ...target, turn_id, expected_statuses: ["starting", "running"],
      changes: {
        last_activity_at, delta_count, ...(first_event_at ? { first_event_at } : {}),
        ...(starting ? { status: "running", ...binding } : {}),
      },
    }, timeoutMs, initial);
    if (turn) {
      await updateSession({ ...target, changes: { last_activity_at } }, timeoutMs);
    } else if (starting && progress.upstream_turn_id) {
      // Stop won the race. Bind only its interrupt target, never revive the Turn.
      await updateTurn({ ...target, turn_id, expected_statuses: ["interrupting"],
        changes: binding }, timeoutMs, initial);
    }
    return { deferred: false };
  } catch (error) {
    const canDefer = error instanceof EffectRuntimeLockTimeoutError || nodeErrCode(error) === "ENOSPC";
    if (params.force || !canDefer) throw error;
    return { deferred: true };
  }
}

/**
 * Buffer live Turn events in memory and flush them in ordered batches.
 *
 * Shares the durable checkpoint with ``loopx/chat/runtime.py:_TurnEventBuffer``:
 * - Serializes flushes per ``(sessionId, turnId)`` and preserves unsent rows on error.
 * - Binds the upstream Turn at start and checkpoints activity through close.
 * - On contention or ``ENOSPC`` during non-forced checkpoints, flushes the primary event journal
 *   and keeps ``metadataDirty`` set rather than abandoning a live turn.
 */
export class TurnEventBuffer {
  private readonly target: JsonObject;
  private readonly eventFlushIntervalMs: number;
  private readonly metadataCheckpointIntervalMs: number;
  private readonly clock: () => number;

  private pending: PendingBufferedEvent[] = [];
  private flushChain: Promise<void> = Promise.resolve();
  private timer: ReturnType<typeof setInterval> | null = null;
  private closed = false;
  private closePromise: Promise<void> | null = null;
  private metadataDirty = false;
  private lastCheckpointAtMs: number;
  private progress: JsonObject;

  private constructor(options: TurnEventBufferOptions, target: JsonObject, initialTurn: JsonObject | null) {
    this.target = target;
    this.eventFlushIntervalMs =
      options.eventFlushIntervalMs ?? DEFAULT_EVENT_FLUSH_INTERVAL_MS;
    this.metadataCheckpointIntervalMs =
      options.metadataCheckpointIntervalMs ?? DEFAULT_METADATA_CHECKPOINT_INTERVAL_MS;
    this.clock = options.clock ?? (() => Date.now());
    this.lastCheckpointAtMs = this.clock();
    this.progress = {
      last_activity_at:
        typeof initialTurn?.last_activity_at === "string"
          ? initialTurn.last_activity_at
          : utcNowIso(),
      first_event_at:
        typeof initialTurn?.first_event_at === "string"
          ? initialTurn.first_event_at
          : null,
      delta_count:
        typeof initialTurn?.delta_count === "number" &&
        Number.isInteger(initialTurn.delta_count)
          ? initialTurn.delta_count
          : 0,
    };
    this.timer = setInterval(() => {
      void this.flush(true).catch(() => {});
    }, this.eventFlushIntervalMs);
    this.timer.unref?.();
  }

  static async create(options: TurnEventBufferOptions): Promise<TurnEventBuffer> {
    const target = {
      runtime_root: options.runtimeRoot,
      session_id: options.sessionId,
      turn_id: options.turnId,
    };
    const loaded = await loadTurn(target).catch(() => ({ turn: null }));
    const turn = isRecord(loaded.turn) ? loaded.turn : null;
    return new TurnEventBuffer(options, target, turn);
  }

  async emit(kind: string, payload: JsonObject): Promise<void> {
    if (this.closed) return;
    const nowIso = utcNowIso();
    this.progress.last_activity_at = nowIso;
    if (!this.progress.first_event_at) {
      this.progress.first_event_at = nowIso;
    }
    if (kind === "answer.delta" || kind === "assistant.delta") {
      this.progress.delta_count = Number(this.progress.delta_count ?? 0) + 1;
    }
    this.metadataDirty = true;
    const event: JsonObject = {
      schema_version: CHAT_EVENT_SCHEMA_VERSION,
      kind,
      created_at: nowIso,
      payload,
    };
    this.pending.push({ event, appendId: randomUUID().replaceAll("-", "") });
    await this.checkpoint(kind === "turn.started" || kind === "native_goal.status",
      kind === "turn.started" ? payload.upstream_turn_id ?? null : undefined);
  }

  flush(deferIfBusy = false): Promise<number> {
    let flushedCount = 0;
    const next = this.flushChain.then(async () => {
      while (this.pending.length > 0) {
        const batch = this.pending.splice(0, this.pending.length);
        const wire = batch.map(({ event, appendId }) => ({
          ...event,
          _append_id: appendId,
        }));
        try {
          const res = await appendEventsBatch({ ...this.target, events: wire, defer_if_busy: deferIfBusy });
          const committed = Array.isArray(res.events) ? res.events : [];
          const byId = new Map<string, JsonObject>();
          for (const row of committed) {
            if (isRecord(row) && typeof row._append_id === "string") {
              byId.set(row._append_id, row);
            }
          }
          for (const item of batch) {
            const committedRow = byId.get(item.appendId);
            if (committedRow) {
              item.event.event_id = committedRow.event_id;
              item.event.sequence = committedRow.sequence;
            }
          }
          flushedCount +=
            typeof res.appended_count === "number" ? res.appended_count : batch.length;
        } catch (error) {
          this.pending = [...batch, ...this.pending];
          throw error;
        }
      }
    });
    this.flushChain = next.catch(() => {});
    return next.then(() => flushedCount);
  }

  async checkpoint(force = false, upstreamTurnId?: unknown): Promise<void> {
    if (!this.metadataDirty) return;
    const now = this.clock();
    if (!force && now - this.lastCheckpointAtMs < this.metadataCheckpointIntervalMs) {
      return;
    }
    const { deferred } = await checkpointTurnProgress({
      ...this.target, force,
      progress: upstreamTurnId === undefined ? this.progress : { ...this.progress, upstream_turn_id: upstreamTurnId },
    });
    if (deferred) {
      try {
        await this.flush(!force);
      } catch (error) {
        // flush() restored the batch with its append IDs. The timer and
        // mandatory close still own delivery if the journal was busy too.
        if (force || !(error instanceof EffectRuntimeLockTimeoutError)) throw error;
      }
    }
    this.metadataDirty = deferred === true;
    this.lastCheckpointAtMs = now;
  }

  close(): Promise<void> {
    if (this.closePromise !== null) return this.closePromise;
    this.closed = true;
    if (this.timer !== null) {
      clearInterval(this.timer);
      this.timer = null;
    }
    this.closePromise = (async () => {
      await this.flush();
      await this.checkpoint(true);
    })();
    return this.closePromise;
  }
}
