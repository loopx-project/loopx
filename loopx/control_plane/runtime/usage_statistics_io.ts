/** Non-blocking, bounded regular-file readers for machine-local usage state. */
import { constants } from "node:fs";
import { open } from "node:fs/promises";
import type { FileHandle } from "node:fs/promises";
import type { Stats } from "node:fs";

const CHUNK_BYTES = 64 * 1024;
const STRICT_UTF8 = new TextDecoder("utf-8", { fatal: true });
const NONBLOCK_READ_FLAGS = constants.O_RDONLY | (constants.O_NONBLOCK ?? 0);

export async function openRegularFile(path: string): Promise<{ handle: FileHandle; stat: Stats }> {
  const handle = await open(path, NONBLOCK_READ_FLAGS);
  try {
    const info = await handle.stat();
    if (!info.isFile()) throw new Error("usage_state_not_regular_file");
    return { handle, stat: info };
  } catch (error) {
    await handle.close().catch(() => undefined);
    throw error;
  }
}

export async function readBoundedRegularUtf8(
  path: string,
  maxBytes: number,
  tooLargeError: string,
): Promise<string> {
  const { handle, stat } = await openRegularFile(path);
  try {
    if (stat.size > maxBytes) throw new Error(tooLargeError);
    const chunks: Buffer[] = [];
    let total = 0;
    const limit = maxBytes + 1;
    while (total < limit) {
      const remaining = limit - total;
      const buffer = Buffer.allocUnsafe(Math.min(CHUNK_BYTES, remaining));
      const { bytesRead } = await handle.read(buffer, 0, buffer.length, null);
      if (bytesRead <= 0) break;
      chunks.push(buffer.subarray(0, bytesRead));
      total += bytesRead;
    }
    if (total > maxBytes) throw new Error(tooLargeError);
    return STRICT_UTF8.decode(Buffer.concat(chunks, total));
  } finally {
    await handle.close().catch(() => undefined);
  }
}
