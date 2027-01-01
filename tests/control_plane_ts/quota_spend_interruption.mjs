// Disposable test child shared by the native suite and the CLI journey.
import fs from "node:fs/promises";
import { readFileSync } from "node:fs";
import { syncBuiltinESMExports } from "node:module";
const { params, boundary } = JSON.parse(readFileSync(0, "utf8"));
const open = fs.open;
fs.open = async (path, ...args) => {
  const file = await open(path, ...args);
  if (String(path).endsWith("index.jsonl")) {
    const write = file.writeFile.bind(file);
    file.writeFile = async (data, ...options) => {
      if (String(data).startsWith("{")) {
        if (boundary === "partial") await write(data.slice(0, 10));
        if (boundary === "partial" || boundary === "opened") process.kill(process.pid, "SIGKILL");
      }
      return write(data, ...options);
    };
  }
  return file;
};
const rename = fs.rename;
fs.rename = async (from, to) => {
  if (boundary === "replace" && to.endsWith("index.jsonl")) process.kill(process.pid, "SIGKILL");
  const receipt = to.includes(".transactions") && to.endsWith(".json");
  const status = receipt ? JSON.parse(await fs.readFile(from, "utf8")).status : null;
  if (boundary === "indexed" && status === "committed") process.kill(process.pid, "SIGKILL");
  await rename(from, to);
  if (boundary === "restored" && to.endsWith("index.jsonl")) {
    process.send("restored");
    await new Promise(resolve => process.once("message", resolve));
  }
  if ((boundary === "prepared" && status === "prepared") ||
      (boundary === "artifacts" && to.endsWith(".md"))) process.kill(process.pid, "SIGKILL");
};
syncBuiltinESMExports();
const { evaluateQuotaSpendCommit } = await import("../../loopx/control_plane/quota/spend_commit.ts");
await evaluateQuotaSpendCommit(params);
