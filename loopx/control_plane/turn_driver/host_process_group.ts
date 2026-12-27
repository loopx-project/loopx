/** Private POSIX cleanup observation; signals alone do not prove termination. */
import {execFile} from "node:child_process";
import {performance} from "node:perf_hooks";
import {setTimeout as delay} from "node:timers/promises";

const CLEANUP_DEADLINE_MS = 1000;

/** Zombies cannot execute; an unknown/non-zombie state must remain live. */
export function hasLiveGroupMembers(snapshot: string, pgid: number): boolean {
  if (!snapshot.trim()) throw new Error("invalid managed Host process-group observation");
  let live = false;
  for (const line of snapshot.split("\n")) {
    if (!line.trim()) continue;
    const match = /^\s*(\d+)\s+(\S+)\s*$/.exec(line);
    if (!match) throw new Error("invalid managed Host process-group observation");
    if (Number(match[1]) === pgid && !match[2].startsWith("Z")) live = true;
  }
  return live;
}

function observeProcessGroupSnapshot(remaining: number, deadline: number): Promise<string> {
  return new Promise<string>((resolve, reject) => {
    execFile("ps", ["-A", "-o", "pgid=", "-o", "stat="],
      {encoding: "utf8", timeout: remaining, killSignal: "SIGKILL", maxBuffer: 1024 * 1024},
      (error, stdout) => error ? reject(new Error(performance.now() >= deadline
        ? "managed Host process group did not stop before cleanup deadline"
        : "managed Host process-group observation failed", {cause: error})) : resolve(stdout));
  });
}

/** Return true once the owned group has no live members within graceMs, or
 * false when live members remain or state observation fails (escalate to SIGKILL). */
export async function waitForProcessGroupGraceStop(pgid: number, graceMs: number): Promise<boolean> {
  const deadline = performance.now() + Math.max(0, graceMs);
  let pollMs = 10;
  while (true) {
    try { process.kill(-pgid, 0); }
    catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === "ESRCH") return true;
      if (code !== "EPERM") return false;
    }
    const remaining = Math.ceil(deadline - performance.now());
    if (remaining <= 0) return false;
    let snapshot: string;
    try { snapshot = await observeProcessGroupSnapshot(remaining, deadline); }
    catch { return false; }
    if (performance.now() >= deadline) return false;
    try {
      if (!hasLiveGroupMembers(snapshot, pgid)) return true;
    } catch {
      return false;
    }
    const waitMs = Math.min(pollMs, Math.max(0, deadline - performance.now()));
    if (waitMs <= 0) return false;
    await delay(waitMs);
    pollMs = Math.min(50, pollMs * 2);
  }
}

/** Wait for absence or an all-zombie group, never for a fixed optimistic delay. */
export async function waitForProcessGroupStop(pgid: number): Promise<void> {
  const deadline = performance.now() + CLEANUP_DEADLINE_MS;
  while (true) {
    const remaining = Math.ceil(deadline - performance.now());
    if (remaining <= 0) throw new Error("managed Host process group did not stop before cleanup deadline");
    try { process.kill(-pgid, 0); }
    catch (error) {
      const code = (error as NodeJS.ErrnoException).code;
      if (code === "ESRCH") return;
      // Darwin can return EPERM for an unreaped dead group. It is not proof
      // of death: require the same fresh state observation as a live group.
      if (code !== "EPERM") throw error;
    }
    // POSIX ps exposes only group/state, not argv or environment. Unlike PID
    // absence alone this also works with orphan zombies awaiting init's reap.
    const snapshot = await observeProcessGroupSnapshot(remaining, deadline);
    // A callback can arrive after the deadline even without an execFile error.
    // Late or empty output must not turn a timed-out observation into absence.
    if (performance.now() >= deadline) throw new Error("managed Host process group did not stop before cleanup deadline");
    if (!hasLiveGroupMembers(snapshot, pgid)) return;
    await delay(Math.min(10, Math.max(0, deadline - performance.now())));
  }
}
