// Real exclusive opens against a live owner. Only clocks and timer dispatch
// are virtual. No host clock, active Goal or running writer is changed.
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { mock } from "node:test";
import { acquireFileMutationLock, mutationLockOwner, releaseFileMutationLock }
  from "../loopx/control_plane/effect_runtime_io.ts";

const root = mkdtempSync(join(tmpdir(), "mutation-wait-"));
const path = join(root, "index.jsonl");
const examples = [];
const wall = Date.now();
try {
  const held = await acquireFileMutationLock(path);
  for (const shift of [60000, -60000, 0]) {
    for (const budget of [0, 1, 24, 25, 26, 40, 50, 51, 125]) {
      for (const jitter of [0, 7]) {
        const delays = [];
        let elapsed = 0;
        mock.method(performance, "now", () => elapsed);
        mock.method(Date, "now", () => wall + elapsed + (delays.length ? shift : 0));
        mock.method(globalThis, "setTimeout", (resume, delay) => {
          assert.ok(delays.length < 8, "wait outlived its budget");
          delays.push(delay);
          elapsed += delay + jitter;
          queueMicrotask(resume);
        });
        try {
          await assert.rejects(acquireFileMutationLock(path, process.pid, budget),
            {code: "mutation_lock_timeout"});
        } finally {
          mock.restoreAll();
        }
        assert.equal((await mutationLockOwner(path)).token, held.token);
        examples.push(`example : trace ${budget} (List.replicate 8 ${jitter}) = [${delays}] := by decide`);
      }
    }
  }
  assert.ok(await releaseFileMutationLock(path, held.token));
  // Probe actual incomplete marker recovery with a stable relationship
  // between clocks. At the deadline a successful reclaim gets one retry.
  const marker = path + ".ts-effect.lock";
  for (const [age, budget] of [[0, 5000], [5000, 5000], [9999, 0], [10000, 0], [9974, 50]]) {
    writeFileSync(marker, '{"pid":');
    const created = statSync(marker).mtimeMs;
    let elapsed = 0, acquired;
    mock.method(performance, "now", () => elapsed);
    mock.method(Date, "now", () => created + age + elapsed);
    mock.method(globalThis, "setTimeout", (resume, delay) => {
      assert.ok(delay > 0 && elapsed + delay <= budget);
      elapsed += delay;
      queueMicrotask(resume);
    });
    try {
      acquired = await acquireFileMutationLock(path, process.pid, budget).catch(error => {
        assert.equal(error.code, "mutation_lock_timeout");
        return null;
      });
    } finally {
      mock.restoreAll();
    }
    if (acquired) assert.ok(await releaseFileMutationLock(path, acquired.token));
    else {
      assert.equal(elapsed, budget);
      assert.equal(readFileSync(marker, "utf8"), '{"pid":');
      rmSync(marker);
    }
    const result = acquired ? `some ${elapsed}` : "none";
    examples.push(`example : ready (10000 - ${age}) (trace ${budget} (List.replicate 201 0)) = ${result} := by native_decide`);
  }
  const spec = readFileSync(new URL("./MutationWait.lean", import.meta.url), "utf8");
  execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
    input: spec + "\nopen MutationWait\n" + examples.join("\n"), timeout: 30000,
  });
  console.log("Lean checked", examples.length, "contended mutation waits.");
} finally {
  rmSync(root, {recursive: true, force: true});
}
