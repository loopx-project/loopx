/** Renew the original canonical execution while its delegated CLI runs.
 * The CLI includes Host execution and independent Turn validation. */
import {canonicalTaskLease} from "../coordination/task_lease_state.ts";
import {leaseEpoch, leaseIsActive, leaseVersion, normalizeTtl, type LeaseRecord} from "../work_items/task_lease_acquire.ts";
import {type JsonObject, requireJsonObject} from "../runtime_decode.ts";
import {parseIsoTimestamp} from "../runtime_timestamp.ts";
import {runHostProcess, type HostProcessRequest, type HostProcessResult, type HostProcessOutput,
  type HostProcessSpawned} from "./host_process.ts";

export const DEFAULT_MAX_LEASE_PROOF_INTERVAL_MS = 30_000;
export const MIN_LEASE_PROOF_INTERVAL_MS = 100;

export interface DelegatedHostLease {
  lease: LeaseRecord;
  renew_argv: string[];
  read_argv: string[];
  ttl_seconds: number;
  max_proof_interval_ms?: number;
}

type LeaseFailureReason = "owner_cancelled" | "execution_proof_rejected" | "lease_inactive"
  | "execution_identity_changed" | "transport_unavailable" | "renewal_rejected"
  | "renewal_not_advanced" | "proved_deadline_elapsed" | "lease_observation_failed";
type LeaseFailureBoundary = "initial_proof" | "renewal" | "final_proof" | "deadline";
interface LeaseFailure {reason: LeaseFailureReason; boundary: LeaseFailureBoundary}
export type LeasedHostProcessResult = HostProcessResult & {lease_failure?: LeaseFailure};

class LeaseSupervisionFailure extends Error {
  readonly reason: LeaseFailureReason;
  constructor(reason: LeaseFailureReason, message: string = reason) {
    super(message);
    this.reason = reason;
  }
}
class LeaseTransportUnavailable extends LeaseSupervisionFailure {
  constructor(message: string) { super("transport_unavailable", message); }
}

export function decodeDelegatedHostLease(raw: unknown): DelegatedHostLease {
  const value = requireJsonObject(raw, "delegated Host lease");
  const record = requireJsonObject(value.lease, "delegated lease record");
  if (typeof record.goal_id !== "string" || typeof record.todo_id !== "string") throw new TypeError("delegated lease identity required");
  const lease = canonicalTaskLease(record, record.goal_id, record.todo_id);
  const argv = (field: string): string[] => {
    const list = value[field];
    if (!Array.isArray(list) || !list.length || list.some(x => typeof x !== "string" || !x || x.includes("\0"))) {
      throw new TypeError("invalid delegated lease command");
    }
    return list as string[];
  };
  let maxProofIntervalMs: number | undefined;
  if (value.max_proof_interval_ms !== undefined) {
    const rawInterval = value.max_proof_interval_ms;
    if (
      typeof rawInterval !== "number" ||
      !Number.isSafeInteger(rawInterval) ||
      rawInterval < MIN_LEASE_PROOF_INTERVAL_MS ||
      rawInterval > DEFAULT_MAX_LEASE_PROOF_INTERVAL_MS
    ) {
      throw new TypeError("invalid delegated lease proof interval");
    }
    maxProofIntervalMs = rawInterval;
  }
  return {
    lease,
    renew_argv: argv("renew_argv"),
    read_argv: argv("read_argv"),
    ttl_seconds: normalizeTtl(value.ttl_seconds),
    ...(maxProofIntervalMs !== undefined ? {max_proof_interval_ms: maxProofIntervalMs} : {}),
  };
}

export async function runLeasedHostProcess(request: HostProcessRequest, context: DelegatedHostLease,
  output: (item: HostProcessOutput) => Promise<void>, owner: AbortSignal,
  spawned?: (item: HostProcessSpawned) => Promise<void>): Promise<LeasedHostProcessResult> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  owner.addEventListener("abort", abort, {once: true});
  if (owner.aborted) abort();
  let lease = context.lease, finished = false;
  let failure: LeaseFailure | undefined;
  let renewalTimer: ReturnType<typeof setTimeout> | undefined;
  let expiryTimer: ReturnType<typeof setTimeout> | undefined;
  let pending: Promise<void> | undefined;
  let provedExpiry: number | undefined;
  let lastMonotonic = performance.now();
  let effectiveWall = Date.now();
  const leaseTime = () => {
    const monotonic = performance.now();
    // Carry elapsed time across wall-clock corrections. A rollback cannot
    // add time to an already observed execution window.
    effectiveWall = Math.max(Date.now(), effectiveWall + (monotonic - lastMonotonic));
    lastMonotonic = monotonic;
    return effectiveWall;
  };
  const timeBeforeExpiry = () => {
    const now = leaseTime();
    if (provedExpiry !== undefined && now >= provedExpiry) {
      throw new LeaseSupervisionFailure("proved_deadline_elapsed");
    }
    return now;
  };
  // A receipt is historical. This exact claim replay proves the original
  // execution is still current and returns its latest version, not a new key.
  const currentProof = (result: JsonObject): LeaseRecord => {
    if (result.ok !== true) throw new LeaseSupervisionFailure("execution_proof_rejected");
    const record = requireJsonObject(result.lease, "delegated current lease");
    const observed = canonicalTaskLease(record, String(lease.goal_id), String(lease.todo_id));
    if (!leaseIsActive(observed, new Date(timeBeforeExpiry()))) throw new LeaseSupervisionFailure("lease_inactive");
    const version = leaseVersion(observed), previousVersion = leaseVersion(lease);
    if (observed.owner !== lease.owner ||
        observed.idempotency_key !== lease.idempotency_key || leaseEpoch(observed) !== leaseEpoch(lease) ||
        version < previousVersion) throw new LeaseSupervisionFailure("execution_identity_changed");
    // leaseIsActive already validated the expiry timestamp.
    const expiry = parseIsoTimestamp(String(observed.expires_at))!.valueOf();
    provedExpiry = provedExpiry === undefined || version > previousVersion ? expiry : Math.min(provedExpiry, expiry);
    return observed;
  };
  const cli = async (argv: string[]): Promise<JsonObject> => {
    let stdout = "";
    const result = await runHostProcess({...request, argv, input: "", timeout_ms: 60_000,
      drain_timeout_ms: 2000, stdout_limit_bytes: 128_000}, async item => {
      if (item.kind === "stdout") stdout += item.text;
    }, controller.signal);
    if (result.outcome !== "exited" || !result.output_complete) {
      throw new LeaseTransportUnavailable("delegated lease command unavailable");
    }
    let raw: unknown;
    try { raw = JSON.parse(stdout); }
    catch { throw new LeaseTransportUnavailable("delegated lease reply unavailable"); }
    const reply = requireJsonObject(raw, "delegated lease reply");
    // The CLI also exits nonzero on explicit refusal. Preserve that decision
    // without retrying, but never accept success from a failed or signalled process.
    if (reply.ok === true && result.returncode !== 0) {
      throw new LeaseTransportUnavailable("delegated lease command failed after output");
    }
    return reply;
  };
  const lose = (reason: LeaseFailureReason, boundary: LeaseFailureBoundary) => {
    // Keep the first failure, before aborting its in-flight transport. A later
    // cancellation or deadline must not replace the original causal boundary.
    failure ??= {reason: owner.aborted ? "owner_cancelled" : reason, boundary};
    abort();
  };
  const reject = (error: unknown, boundary: LeaseFailureBoundary) => {
    const reason = error instanceof LeaseSupervisionFailure ? error.reason : "lease_observation_failed";
    lose(reason, reason === "proved_deadline_elapsed" ? "deadline" : boundary);
  };
  const clearTimers = () => {
    clearTimeout(renewalTimer); clearTimeout(expiryTimer);
  };
  const schedule = (afterRenewal: boolean) => {
    clearTimers();
    const remaining = (provedExpiry ?? 0) - leaseTime();
    if (remaining <= 0) { lose("proved_deadline_elapsed", "deadline"); return; }
    // Stop at the last proved deadline even if renewal or its transport hangs.
    expiryTimer = setTimeout(() => lose("proved_deadline_elapsed", "deadline"), Math.ceil(remaining));
    // A returned Host still needs final proof under the latest proved expiry.
    // Only periodic renewal ends at Host return; expiry supervision does not.
    if (finished) return;
    // Admission or a periodic proof can cross the lease midpoint.
    // Do not spend half the remaining recovery window waiting again. After
    // renewal keep the bounded cadence even for second-rounded short leases.
    const maxProofIntervalMs = context.max_proof_interval_ms ?? DEFAULT_MAX_LEASE_PROOF_INTERVAL_MS;
    const halfRemaining = Math.floor(remaining / 2);
    const untilMidpoint = Math.ceil(remaining - context.ttl_seconds * 500);
    renewalTimer = setTimeout(() => {
      pending = (async () => {
        try {
          // Keep the existing revocation/proof cadence, but do not rewrite a
          // long-lived lease on every observation. Renew in its latter half;
          // this leaves the same retry/deadline supervision for short leases.
          const remaining = (provedExpiry ?? 0) - timeBeforeExpiry();
          const renew = remaining <= context.ttl_seconds * 500;
          if (renew) {
            const argv = [...context.renew_argv, "--expected-version", String(leaseVersion(lease)),
              "--ttl-seconds", String(context.ttl_seconds)];
            let renewed: JsonObject;
            try { renewed = await cli(argv); }
            catch (error) {
              if (!(error instanceof LeaseTransportUnavailable) || controller.signal.aborted) throw error;
              // One bounded same-intent recovery for a lost response. Never
              // adopt a newer version by editing the rejected renewal request.
              renewed = await cli(argv);
            }
            if (renewed.ok !== true) throw new LeaseSupervisionFailure("renewal_rejected");
          }
          const observed = currentProof(await cli(context.read_argv));
          if (renew && leaseVersion(observed) <= leaseVersion(lease)) throw new LeaseSupervisionFailure("renewal_not_advanced");
          lease = observed;
          schedule(renew);
        } catch (error) { reject(error, "renewal"); }
      })();
    }, Math.max(1, Math.min(maxProofIntervalMs, halfRemaining, afterRenewal ? halfRemaining : untilMidpoint)));
  };
  try {
    // No Host input or process launch precedes current execution readback.
    try {
      lease = currentProof(await cli(context.read_argv));
      schedule(false);
    } catch (error) { reject(error, "initial_proof"); }
    // The CLI's TERM adapter unwinds the nested Host transport (bounded at
    // five seconds). Allow that acknowledgement before a forced group kill.
    // This is private supervisor behavior, not a model-controlled timeout.
    const result = await runHostProcess(request, output, controller.signal, 6000, {spawned});
    // Keep the proved expiry armed while a renewal reply is in flight. A
    // returned model result cannot make a hung lease transport authoritative.
    finished = true;
    clearTimeout(renewalTimer);
    await pending;
    if (!failure) {
      try { lease = currentProof(await cli(context.read_argv)); }
      catch (error) { reject(error, "final_proof"); }
    }
    finished = true;
    clearTimers();
    return failure ? {...result, outcome: "cancelled", output_complete: false, lease_failure: failure} : result;
  } finally {
    finished = true;
    clearTimers();
    abort();
    await pending;
    owner.removeEventListener("abort", abort);
  }
}
