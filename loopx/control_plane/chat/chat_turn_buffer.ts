import { randomUUID } from "node:crypto";
import { resolve } from "node:path";
import type { JsonObject } from "../effect_program.ts";
import { appendEventsBatch } from "./chat_event_store.ts";
import { updateSession } from "./chat_session_store.ts";
import { CHAT_EVENT_SCHEMA_VERSION, isRecord, nodeErrCode, utcNowIso } from "./chat_store_io.ts";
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

/**
 * Buffer live Turn events in memory and flush them in ordered batches.
 *
 * Matches ``loopx/chat/runtime.py:_TurnEventBuffer``:
 * - Serializes flushes per ``(sessionId, turnId)`` and preserves unsent rows on error.
 * - Checkpoints ``last_activity_at``, ``first_event_at``, ``delta_count``, ``status``,
 *   and ``upstream_turn_id`` on the configured cadence, forcing on ``turn.started`` and ``close()``.
 * - On ``ENOSPC`` during non-forced checkpoints, flushes the primary event journal
 *   and keeps ``metadataDirty`` set rather than abandoning a live turn.
 */
export class TurnEventBuffer {
  private readonly runtimeRoot: string;
  private readonly sessionId: string;
  private readonly turnId: string;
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

  private constructor(options: TurnEventBufferOptions, initialTurn: JsonObject | null) {
    this.runtimeRoot = options.runtimeRoot;
    this.sessionId = options.sessionId;
    this.turnId = options.turnId;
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
      void this.flush().catch(() => {});
    }, this.eventFlushIntervalMs);
    this.timer.unref?.();
  }

  static async create(options: TurnEventBufferOptions): Promise<TurnEventBuffer> {
    const loaded = await loadTurn({
      runtime_root: options.runtimeRoot,
      session_id: options.sessionId,
      turn_id: options.turnId,
    }).catch(() => ({ turn: null }));
    const turn = isRecord(loaded.turn) ? loaded.turn : null;
    return new TurnEventBuffer(options, turn);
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
    if (kind === "turn.started") {
      this.progress.status = "running";
      this.progress.upstream_turn_id = payload.upstream_turn_id ?? null;
    }
    this.metadataDirty = true;
    const event: JsonObject = {
      schema_version: CHAT_EVENT_SCHEMA_VERSION,
      kind,
      created_at: nowIso,
      payload,
    };
    this.pending.push({ event, appendId: randomUUID().replaceAll("-", "") });
    await this.checkpoint(kind === "turn.started" || kind === "native_goal.status");
  }

  flush(): Promise<number> {
    let flushedCount = 0;
    const next = this.flushChain.then(async () => {
      while (this.pending.length > 0) {
        const batch = this.pending.splice(0, this.pending.length);
        const wire = batch.map(({ event, appendId }) => ({
          ...event,
          _append_id: appendId,
        }));
        try {
          const res = await appendEventsBatch({
            runtime_root: this.runtimeRoot,
            session_id: this.sessionId,
            turn_id: this.turnId,
            events: wire,
          });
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

  async checkpoint(force = false): Promise<void> {
    if (!this.metadataDirty) return;
    const now = this.clock();
    if (!force && now - this.lastCheckpointAtMs < this.metadataCheckpointIntervalMs) {
      return;
    }
    const changes: JsonObject = { ...this.progress };
    if (!changes.first_event_at) {
      delete changes.first_event_at;
    }
    const expectedStatuses = Object.hasOwn(changes, "status")
      ? ["starting", "running"]
      : undefined;
    try {
      await updateTurn({
        runtime_root: this.runtimeRoot,
        session_id: this.sessionId,
        turn_id: this.turnId,
        ...(expectedStatuses ? { expected_statuses: expectedStatuses } : {}),
        changes,
      });
      await updateSession({
        runtime_root: this.runtimeRoot,
        session_id: this.sessionId,
        changes: { last_activity_at: String(changes.last_activity_at) },
      });
    } catch (error) {
      if (force || nodeErrCode(error) !== "ENOSPC") {
        throw error;
      }
      await this.flush();
      this.lastCheckpointAtMs = now;
      return;
    }
    this.metadataDirty = false;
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
