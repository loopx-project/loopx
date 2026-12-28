// Synthetic serial pipeline. The worker receives latencies only, never the answer key.
import { readFileSync } from "node:fs";

const mode = process.argv[2];
if (!["rescan", "prefix", "unclamped"].includes(mode ?? "")) throw new Error("Unknown operator");
const cases: number[][] = JSON.parse(readFileSync(0, "utf8"));
let additions = 0;
const traces = cases.map(ticks => {
  let elapsed = 0;
  return ticks.map((_, end) => {
    if (mode === "rescan") elapsed = 0;
    for (let i = mode === "rescan" ? 0 : end; i <= end; i++) {
      elapsed += mode === "unclamped" ? ticks[i] : Math.max(1, ticks[i]);
      additions++;
    }
    return elapsed;
  });
});
console.log(JSON.stringify({ traces, additions }));
