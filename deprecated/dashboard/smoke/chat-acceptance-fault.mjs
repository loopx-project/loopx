// The native transaction, not the Python adapter, appends the transcript and queue.
import { existsSync, readFileSync } from "node:fs";
import fs from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
import { join, resolve, sep } from "node:path";

const root = process.env.LOOPX_TEST_CHAT_ROOT;
const open = fs.open;
let armed = true;
fs.open = async function (path, ...args) {
  const handle = await open(path, ...args);
  if (!armed || typeof path !== "string" || !resolve(path).startsWith(root + sep)) return handle;
  if (process.env.LOOPX_TEST_CHAT_FAULT === "readback") {
    const target = join(root, "read-target");
    if (existsSync(target) && resolve(path) === readFileSync(target, "utf8")) {
      handle.readFile = async () => {
        armed = false;
        await fs.writeFile(join(root, "injected"), "1");
        throw Object.assign(new Error("private read fault"), { code: "EIO", syscall: "read" });
      };
    }
    return handle;
  }
  const before = process.env.LOOPX_TEST_CHAT_FAULT === "before_transcript";
  if (!path.endsWith(before ? "messages.jsonl" : ".events.jsonl")) return handle;
  const write = handle.writeFile.bind(handle);
  handle.writeFile = async (data, ...options) => {
    if (!armed || !String(data).includes(before ? '"user"' : '"turn.queued"')) return write(data, ...options);
    armed = false;
    if (!before) {
      await write(data, ...options);
      await handle.sync();
    }
    await fs.writeFile(join(root, "injected"), "1");
    throw Object.assign(new Error("private storage fault"), { code: "EIO", syscall: "write" });
  };
  return handle;
};
syncBuiltinESMExports();
