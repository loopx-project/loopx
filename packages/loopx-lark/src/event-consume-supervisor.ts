import { spawn, type ChildProcess } from "node:child_process";
import { createInterface } from "node:readline";
import { resolveLarkProcess, withLarkProfileArgs, type LarkProcessOptions } from "./cli-runner.ts";
import {
  DEFAULT_BOT_EVENT_BUS_LEASE_TTL_MS,
  acquireBotEventBusLease,
  isValidLarkAppId,
  releaseBotEventBusLease,
  renewBotEventBusLease,
  type BotEventBusLeaseOutcome,
  type BotEventBusLeaseRecord,
  type BotEventBusOwnerStack,
} from "./event-bus-lease.ts";

export type LarkEventConsumeStatus = "off" | "connecting" | "live" | "busy-elsewhere" | "console-off" | "unavailable" | "error";
export type LarkEventConsumeDiagnostic = "busy-elsewhere" | "console-off" | "unavailable" | "ready" | null;

const asRecord = (v: unknown): Record<string, any> =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, any>) : {};

export function classifyLarkEventConsumeDiagnostic(
  text: string,
  options: { preflight?: boolean } = {},
): LarkEventConsumeDiagnostic {
  if (/another event bus is already connected/i.test(text)) return "busy-elsewhere";
  if (/console_event_published[^\n]*(?:blocked|missing|not.ok)|event types not subscribed|subscribe.*event.*console/i.test(text)) {
    return "console-off";
  }
  if (/not logged in|credentials.*(?:missing|unavailable)|login required/i.test(text)) return "unavailable";
  if (!options.preflight && /\bready\b/i.test(text)) return "ready";
  return null;
}

export function defaultLarkEventConsumeRetryDelayMs(status: LarkEventConsumeStatus, attempt: number): number {
  if (status === "busy-elsewhere" || status === "console-off") return 600_000;
  if (status === "unavailable") return 300_000;
  return Math.min(300_000, 5_000 * 2 ** Math.min(attempt, 6));
}

export interface LarkEventConsumePreflightDecision {
  proceed: boolean;
  status?: Exclude<LarkEventConsumeStatus, "off" | "connecting" | "live">;
  retry?: boolean;
  botAppId?: string | null;
}

export interface LarkEventConsumeLeaseConfig {
  leaseDir: string;
  ownerStack: BotEventBusOwnerStack;
  holderId: string;
  ttlMs?: number;
  onLeaseConflict?: (outcome: BotEventBusLeaseOutcome) => void;
  onLeaseAcquired?: (lease: BotEventBusLeaseRecord) => void;
}

export interface LarkEventConsumeCloseInfo {
  code: number | null;
  diagnostics: string;
  spawnError?: NodeJS.ErrnoException;
}

export interface LarkEventConsumeSupervisorOptions extends LarkProcessOptions {
  eventKey: string;
  identity: "bot" | "user";
  profile?: string | null;
  preflight?: boolean;
  preflightTimeoutMs?: number;
  beforeConnect?: (isCurrent: () => boolean) => Promise<LarkEventConsumePreflightDecision> | LarkEventConsumePreflightDecision;
  lease?: LarkEventConsumeLeaseConfig;
  schedule?: (callback: () => void, delayMs: number) => () => void;
  computeRetryDelayMs?: (status: LarkEventConsumeStatus, attempt: number) => number;
  resetAttemptsOnReady?: boolean;
  onMalformedJson?: "error" | "ignore";
  onLiveProcessSpawned?: () => void;
  onLiveProcessClosed?: () => void;
  shouldDisableOnClose?: (info: LarkEventConsumeCloseInfo) => boolean;
  onStatusChange?: (status: LarkEventConsumeStatus) => void;
  onEvent: (
    payload: unknown,
    helpers: { markLive: () => void; diagnoseErrorPayload: (errorPayload: unknown) => void },
  ) => void;
}

export class LarkEventConsumeSupervisor {
  private status: LarkEventConsumeStatus = "off";
  private child: ChildProcess | null = null;
  private cancelRetry?: () => void;
  private attempts = 0;
  private generation = 0;
  private running = false;
  private disabled = false;
  private heldLease: { leaseDir: string; botAppId: string; leaseToken: string; ttlMs: number } | null = null;
  private leaseRenewTimer: NodeJS.Timeout | null = null;
  private readonly retiring = new Set<Promise<void>>();
  private readonly options: LarkEventConsumeSupervisorOptions;

  constructor(options: LarkEventConsumeSupervisorOptions) {
    this.options = options;
  }

  currentStatus(): LarkEventConsumeStatus { return this.status; }
  isRunning(): boolean { return this.running && !this.disabled; }
  isDisabled(): boolean { return this.disabled; }
  hasActiveOrScheduledWork(): boolean { return Boolean(this.child || this.cancelRetry); }
  resetDisabled(): void { this.disabled = false; }

  reportError(): void {
    if (this.running && !this.disabled) this.setStatus("error");
  }

  start(): void {
    if (this.disabled || this.running) return;
    this.running = true;
    void this.connect(++this.generation);
  }

  stop(resetStatus: LarkEventConsumeStatus = "off"): Promise<void> {
    this.running = false;
    this.generation += 1;
    this.cancelRetry?.();
    this.cancelRetry = undefined;
    this.retireConsumer();
    this.status = resetStatus;
    return Promise.all([...this.retiring]).then(() => undefined);
  }

  private setStatus(next: LarkEventConsumeStatus): void {
    if (!this.running) return;
    this.status = next;
    this.options.onStatusChange?.(next);
  }

  private retireConsumer(): void {
    const child = this.child;
    this.child = null;
    const held = this.heldLease;
    this.heldLease = null;
    if (this.leaseRenewTimer) clearInterval(this.leaseRenewTimer);
    this.leaseRenewTimer = null;
    const release = () => {
      if (held) {
        try { releaseBotEventBusLease(held); } catch { /* expires if storage is unavailable */ }
      }
    };
    if (!child) return release();
    // Keep ownership until this exact child closes. Its delayed close must
    // never mutate a replacement generation's lease or renewal timer.
    const killTimer = setTimeout(() => { try { child.kill("SIGKILL"); } catch { /* dead */ } }, 2_000);
    killTimer.unref?.();
    child.once("close", () => {
      clearTimeout(killTimer);
      release();
    });
    try { child.kill("SIGTERM"); } catch { /* exited */ }
  }

  private acquireLease(botAppId?: string | null): boolean {
    const cfg = this.options.lease;
    if (this.options.identity !== "bot" || !cfg) return true;
    // An unresolved identity must never turn a leased bot into an unleased one.
    if (!isValidLarkAppId(botAppId)) {
      this.setStatus("unavailable");
      this.retry(this.generation);
      return false;
    }
    const ttlMs = cfg.ttlMs ?? DEFAULT_BOT_EVENT_BUS_LEASE_TTL_MS;
    let outcome: BotEventBusLeaseOutcome;
    try {
      outcome = acquireBotEventBusLease({
        leaseDir: cfg.leaseDir,
        botAppId,
        profile: this.options.profile,
        ownerStack: cfg.ownerStack,
        holderId: cfg.holderId,
        ttlMs,
      });
    } catch {
      this.setStatus("error");
      this.retry(this.generation);
      return false;
    }
    if (!outcome.ok || !outcome.lease) {
      cfg.onLeaseConflict?.(outcome);
      this.setStatus("busy-elsewhere");
      this.retry(this.generation);
      return false;
    }
    this.heldLease = { leaseDir: cfg.leaseDir, botAppId: outcome.lease.bot_app_id, leaseToken: outcome.lease.lease_token, ttlMs };
    const generation = this.generation;
    const timer = setInterval(() => {
      if (!this.running || generation !== this.generation || !this.heldLease) return;
      let failed: BotEventBusLeaseOutcome | undefined;
      try {
        failed = renewBotEventBusLease(this.heldLease);
        if (failed.ok) return;
      } catch { /* ownership uncertain */ }
      // Invalidate the preflight and any buffered event lines before killing.
      const next = ++this.generation;
      this.retireConsumer();
      if (failed) cfg.onLeaseConflict?.(failed);
      this.setStatus(failed?.status === "busy_elsewhere" ? "busy-elsewhere" : "error");
      this.retry(next);
    }, Math.floor(ttlMs / 3));
    timer.unref?.();
    this.leaseRenewTimer = timer;
    cfg.onLeaseAcquired?.(outcome.lease);
    return true;
  }

  private retry(generation: number): void {
    if (!this.running || this.disabled || generation !== this.generation || this.cancelRetry) return;
    const slow = this.status === "busy-elsewhere" || this.status === "console-off" || this.status === "unavailable";
    const attempt = slow ? this.attempts : this.attempts++;
    const delayMs = (this.options.computeRetryDelayMs ?? defaultLarkEventConsumeRetryDelayMs)(this.status, attempt);
    const schedule =
      this.options.schedule
      ?? ((cb: () => void, ms: number) => {
        const t = setTimeout(cb, ms);
        t.unref?.();
        return () => clearTimeout(t);
      });
    this.cancelRetry = schedule(() => {
      this.cancelRetry = undefined;
      if (this.running && !this.disabled && generation === this.generation) void this.connect(generation);
    }, delayMs);
  }

  private async connect(generation: number): Promise<void> {
    const isCurrent = () => this.running && !this.disabled && generation === this.generation;
    if (this.retiring.size) await Promise.all(this.retiring);
    if (!isCurrent()) return;
    this.setStatus("connecting");
    let botAppId: string | null | undefined;
    if (this.options.beforeConnect) {
      let decision: LarkEventConsumePreflightDecision;
      try { decision = await this.options.beforeConnect(isCurrent); }
      catch { decision = { proceed: false, status: "error", retry: true }; }
      if (!isCurrent()) return;
      if (!decision.proceed) {
        this.setStatus(decision.status ?? "unavailable");
        if (decision.retry !== false) this.retry(generation);
        return;
      }
      botAppId = decision.botAppId;
    }
    if (this.acquireLease(botAppId)) this.launch(generation, this.options.preflight !== false);
  }

  private launch(generation: number, preflight: boolean): void {
    const isCurrent = () => this.running && !this.disabled && generation === this.generation;
    if (!isCurrent()) return;
    const { executable, env } = resolveLarkProcess(this.options);
    const args = withLarkProfileArgs(
      ["event", "consume", this.options.eventKey, "--as", this.options.identity, ...(preflight ? ["--dry-run"] : [])],
      this.options.profile,
    );
    const child = spawn(executable, args, {
      env,
      stdio: ["pipe", "pipe", "pipe"],
      ...(preflight ? { timeout: this.options.preflightTimeoutMs ?? 20_000 } : {}),
    });
    this.child = child;

    let output = "";
    let diagnostics = "";
    let malformed = false;
    let spawnError: NodeJS.ErrnoException | undefined;
    let settled = false;
    let resolveClosed!: () => void;
    const closedPromise = new Promise<void>((resolve) => { resolveClosed = resolve; });
    this.retiring.add(closedPromise);

    const markLive = (resetAttempts = true) => {
      if (!isCurrent()) return;
      if (resetAttempts) this.attempts = 0;
      if (this.status === "connecting") this.setStatus("live");
    };

    const diagnose = (text: string) => {
      if (!isCurrent()) return;
      const kind = classifyLarkEventConsumeDiagnostic(text, { preflight });
      if (kind === "busy-elsewhere") {
        this.setStatus("busy-elsewhere");
        try { child.kill("SIGTERM"); } catch { /* exited */ }
      } else if (kind === "console-off" || kind === "unavailable") {
        this.setStatus(kind);
      } else if (kind === "ready") {
        markLive(this.options.resetAttemptsOnReady === true);
      }
    };

    child.stderr?.on("data", (chunk) => {
      diagnostics = (diagnostics + String(chunk)).slice(-16_000);
      diagnose(diagnostics);
    });

    if (preflight) {
      child.stdout?.on("data", (chunk) => {
        output = (output + String(chunk)).slice(-128_000);
        diagnose(output);
      });
    } else if (child.stdout) {
      createInterface({ input: child.stdout, crlfDelay: Infinity }).on("line", (line) => {
        if (!isCurrent()) return;
        if (!line.trimStart().startsWith("{")) {
          diagnose(line);
          return;
        }
        try {
          this.options.onEvent(JSON.parse(line), {
            markLive,
            diagnoseErrorPayload: (errPayload) => diagnose(JSON.stringify(errPayload)),
          });
        } catch {
          if ((this.options.onMalformedJson ?? "error") === "error") {
            malformed = true;
            this.setStatus("error");
          }
        }
      });
    }

    child.on("error", (error) => {
      spawnError = error as NodeJS.ErrnoException;
      if (isCurrent()) this.setStatus(spawnError.code === "ENOENT" ? "unavailable" : "error");
    });

    child.on("close", (code, signal) => {
      if (settled) return;
      settled = true;
      if (this.child === child) this.child = null;
      this.retiring.delete(closedPromise);
      resolveClosed();
      if (!isCurrent()) return;
      if (!preflight) this.options.onLiveProcessClosed?.();
      if (!preflight && this.options.shouldDisableOnClose?.({ code, diagnostics, spawnError })) {
        this.disabled = true;
        this.retireConsumer();
        return;
      }
      if (preflight && output.trimStart().startsWith("{")) {
        try {
          const decision = asRecord(asRecord(JSON.parse(output).data).decision);
          const conds = Array.isArray(decision.preconditions) ? decision.preconditions : [];
          if (conds.some((c) => asRecord(c).name === "console_event_published" && asRecord(c).status !== "ok")) {
            this.setStatus("console-off");
          } else if (conds.some((c) => asRecord(c).name === "credentials_available" && asRecord(c).status !== "ok")) {
            this.setStatus("unavailable");
          } else if (code === 0 && !signal && decision.status === "ready") {
            this.launch(generation, false);
            return;
          } else {
            this.setStatus("error");
          }
        } catch {
          this.setStatus("error");
        }
      } else if (!["busy-elsewhere", "console-off", "unavailable"].includes(this.status)) {
        this.setStatus("error");
      }
      if (malformed && this.status === "live") this.setStatus("error");
      this.retireConsumer();
      this.retry(generation);
    });
    if (!preflight) this.options.onLiveProcessSpawned?.();
  }
}
