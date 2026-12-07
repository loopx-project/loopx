import { Worker } from "node:worker_threads";

let worker: Worker | undefined;
let idle: ReturnType<typeof setTimeout> | undefined;
let busy = false;

function forget(active: Worker) {
  if (worker !== active) return;
  clearTimeout(idle);
  worker = undefined;
}

function retire(active: Worker) {
  if (worker !== active) return;
  forget(active);
  void active.terminate().catch(() => {});
}

function start() {
  const active = new Worker(new URL("./measure-worker.cjs", import.meta.url));
  active.on("error", () => forget(active));
  active.once("exit", () => forget(active));
  return active;
}

export async function measure(request: Record<string, unknown>) {
  const text = request.text;
  if (request.encoding !== "o200k_base" || typeof text !== "string" ||
      busy || Buffer.byteLength(text, "utf8") > 1024 * 1024) return null;
  busy = true;
  try {
    clearTimeout(idle);
    const active = worker ??= start();
    active.ref();
    return await new Promise((resolve) => {
      function finish(result: unknown) {
        clearTimeout(timeout);
        active.off("message", reply);
        active.off("exit", failed);
        active.off("error", failed);
        resolve(result);
      }
      function failed() {
        retire(active);
        finish(null);
      }
      function reply(value: unknown) {
        idle = setTimeout(() => retire(active), 5000);
        idle.unref();
        active.unref();
        finish(value);
      }
      const timeout = setTimeout(failed, 2000);
      active.once("message", reply);
      active.once("exit", failed);
      active.once("error", failed);
      try { active.postMessage(text); } catch { failed(); }
    });
  } catch {
    return null;
  } finally {
    busy = false;
  }
}
