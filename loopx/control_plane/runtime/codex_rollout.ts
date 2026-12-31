import {open, realpath} from "node:fs/promises";
import {isAbsolute, relative, sep} from "node:path";

const HEADER_BYTES = 2 * 1024 * 1024;
const TAIL_BYTES = 8 * 1024 * 1024;
const unavailable = (reason: string) => ({status: "unavailable" as const, reason});

/** Bind the header to the selected thread and classify only complete records in the frozen tail. */
export async function observeCodexRollout<T>(
  params: Record<string, unknown>,
  classify: (lines: string[], sessionProvider: unknown, thread: string) => T,
): Promise<T | ReturnType<typeof unavailable>> {
  const {home, path, thread_id: thread} = params;
  if (typeof home !== "string" || typeof path !== "string" || typeof thread !== "string" || !thread)
    return unavailable("session_not_bound");
  try {
    const root = await realpath(home), source = await realpath(path);
    const child = relative(root, source);
    if (!child || child === ".." || child.startsWith(`..${sep}`) || isAbsolute(child))
      return unavailable("source_outside_home");
    const file = await open(source, "r");
    try {
      const start = await file.stat();
      const header = Buffer.alloc(Math.min(start.size, HEADER_BYTES));
      const read = await file.read(header, 0, header.length, 0);
      if (read.bytesRead !== header.length) return unavailable("source_changed_during_read");
      const lf = header.indexOf(10);
      if (lf < 0) return unavailable("session_header_incomplete_or_oversized");
      const meta: unknown = JSON.parse(header.subarray(0, lf).toString("utf8"));
      if (!isRecord(meta) || meta.type !== "session_meta" || !isRecord(meta.payload)
        || (meta.payload.id ?? meta.payload.session_id) !== thread) return unavailable("session_identity_mismatch");

      // Include one preceding byte so a newline immediately before the window
      // preserves its first record. Reuse any bytes already read with the header.
      const offset = Math.max(0, start.size - TAIL_BYTES - 1);
      let tail = header;
      if (start.size > header.length) {
        tail = Buffer.alloc(start.size - offset);
        const copied = offset < header.length ? header.copy(tail, 0, offset) : 0;
        const rest = await file.read(tail, copied, tail.length - copied, offset + copied);
        if (rest.bytesRead !== tail.length - copied) return unavailable("source_changed_during_read");
      }
      const first = start.size > TAIL_BYTES ? tail.indexOf(10) + 1 : 0;
      const last = tail.lastIndexOf(10); // Exclude unfinished appends before decoding.
      const lines = last > first ? tail.toString("utf8", first, last).split("\n") : [];
      const result = classify(lines, meta.payload.model_provider, thread);
      const end = await file.stat();
      if (end.ino !== start.ino || end.size < start.size) return unavailable("source_changed_during_read");
      return result;
    } finally { await file.close(); }
  } catch { return unavailable("host_record_unavailable"); }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
