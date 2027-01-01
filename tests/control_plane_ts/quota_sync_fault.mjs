// Isolated child: fail only the selected sync and keep all other I/O real.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs/promises";
import { readFileSync } from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { dirname, join } from "node:path";

const { params, first } = JSON.parse(readFileSync(0, "utf8"));
const runs = join(params.runtime_root, "goals", params.goal_id, "runs");
const index = join(runs, "index.jsonl");
const open = fs.open;
const rename = fs.rename;
let receipt;
let fault;
let events;
const trace = [];
fs.rename = async (from, to) => {
  if (to.includes(".transactions") && to.endsWith(".json")) {
    receipt = to;
    if (JSON.parse(await fs.readFile(from, "utf8")).status === "committed") {
      events.push("commit");
    }
  }
  return rename(from, to);
};
fs.open = async (path, ...args) => {
  const handle = await open(path, ...args);
  const sync = handle.sync.bind(handle);
  handle.sync = async () => {
    const stage = path === index ? "file"
      : path === runs && events.includes("file") ? "directory"
      : receipt && path === dirname(receipt) && events.includes("directory") ? "receipt"
      : null;
    if (stage && stage === fault) throw Object.assign(new Error("sync " + stage), { code: "EIO" });
    await sync();
    if (stage) events.push(stage);
  };
  return handle;
};
syncBuiltinESMExports();

const execute = process.argv[2] === "spend"
  ? (await import("../../loopx/control_plane/quota/spend_commit.ts")).evaluateQuotaSpendCommit
  : (await import("../../loopx/control_plane/quota/void_commit.ts")).evaluateQuotaVoidCommit;
const attempt = async stage => {
  events = [];
  fault = stage;
  if (stage) {
    await assert.rejects(execute(params), {code: "EIO", message: "sync " + stage});
  } else {
    assert.equal((await execute(params)).status, "replayed");
  }
  trace.push(...events, stage ? "retry" : "ack");
};
await attempt(first);
const visible = await fs.readFile(index, "utf8");
const rows = visible.trim().split("\n").map(line => JSON.parse(line));
const field = process.argv[2] === "spend" ? "quota_spend_commit" : "quota_void_commit";
assert.equal(rows.filter(r => r[field]?.effect_id === params.effect_id).length, 1);
const pending = first === "receipt" ? [] : ["file", "directory", "receipt"];
for (const [i, stage] of [...pending, "receipt", null].entries()) {
  const status = i < pending.length ? "prepared" : "committed";
  assert.equal(JSON.parse(await fs.readFile(receipt, "utf8")).status, status);
  await attempt(stage);
  assert.equal(await fs.readFile(index, "utf8"), visible);
}
assert.deepEqual(events, ["file", "directory", "receipt"]);
if (process.argv[2] === "spend" && first === "receipt") {
  for (const operation of ["verify_committed", "replay"]) {
    trace.push("retry");
    const confirmation = operation === "replay" ? {
      ...params, operation, spend_request: { slots: 1, source: params.source },
    } : { ...params, operation };
    events = [];
    fault = "file";
    const inspect = await execute({ ...confirmation, execute: false, read_only: true });
    assert.equal(inspect.payload.ok, true);
    assert.deepEqual(events, []);
    await assert.rejects(execute(confirmation), { code: "EIO", message: "sync file" });
    trace.push(...events, "retry");
    events = [];
    fault = null;
    const confirmed = await execute(confirmation);
    assert.equal(confirmed.payload.ok, true);
    assert.deepEqual(events, ["file", "directory", "receipt"]);
    assert.equal(await fs.readFile(index, "utf8"), visible);
    trace.push(...events, "ack");
  }
}
if (process.env.LOOPX_TEST_NATIVE_LEAN === "1") {
  const model = await fs.readFile(new URL("../../regression/QuotaDurability.lean", import.meta.url), "utf8");
  const steps = trace.map(stage => "." + stage).join(", ");
  execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
    input: model + "\n#guard IndexSync.check {} [" + steps + "]\n", timeout: 10000,
  });
}
