#!/usr/bin/env python3
"""R1 paired cost benchmark for LoopX OarSessionHost (Phase 1).

Measures:
1. Lazy per-runtime import (`@botiverse/oar/runtimes/codex`) heap/RSS vs root `@botiverse/oar` barrel.
2. Persistent Keep-Alive `OarSessionClient` health/probe latency vs one-shot Node subprocess startup.
3. Persistent multi-turn `OarSessionHub` throughput and abort-to-cleanup latency using `@botiverse/oar/testing`.

Public-safe, offline, zero paid API calls.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.hosts.oar_client import OarSessionClient


def _measure_node_import_rss(expr: str) -> dict[str, float]:
    node = shutil.which("node")
    assert node, "Node.js 24+ is required"
    script = (
        f"const t0 = performance.now(); {expr}; const dt = performance.now() - t0; "
        "const m = process.memoryUsage(); "
        "console.log(JSON.stringify({ms: +dt.toFixed(1), rss_mb: +(m.rss/1048576).toFixed(1), heap_mb: +(m.heapUsed/1048576).toFixed(1)}));"
    )
    out = subprocess.check_output(
        [node, "--no-warnings", "--input-type=module", "-e", script],
        cwd=str(REPO_ROOT),
        text=True,
    )
    return json.loads(out.strip())


def _measure_scripted_hub() -> dict[str, float]:
    node = shutil.which("node")
    assert node, "Node.js 24+ is required"
    script = """
import { performance } from "node:perf_hooks";
import { setTimeout as sleep } from "node:timers/promises";
import { scriptedRuntime } from "@botiverse/oar/testing";
import { OarSessionHub } from "./loopx/control_plane/oar/session_hub.ts";

const rt = scriptedRuntime({
  id: "bench-scripted",
  turn: async (t) => {
    if (t.input === "abort-me") {
      await sleep(5000, undefined, { signal: t.signal }).catch(() => {});
      return;
    }
    t.say("ok:" + t.input);
  },
});
const hub = new OarSessionHub({ runtimeResolver: async () => rt });
const tOpen0 = performance.now();
await hub.openSession({ sessionKey: "b1", runtimeId: "bench-scripted", cwd: process.cwd() });
const openMs = performance.now() - tOpen0;

const tTurns0 = performance.now();
for (let i = 0; i < 50; i++) {
  const r = await hub.sendPrompt({ sessionKey: "b1", input: "msg-" + i });
  if (r.kind !== "ended") throw new Error("unexpected " + r.kind);
}
const fiftyTurnsMs = performance.now() - tTurns0;

const pAbort = hub.sendPrompt({ sessionKey: "b1", input: "abort-me" });
await sleep(10);
const tAbort0 = performance.now();
await hub.abortTurn("b1");
await pAbort;
const abortMs = performance.now() - tAbort0;
await hub.disposeAll();
console.log(JSON.stringify({
  open_ms: +openMs.toFixed(2),
  fifty_warm_turns_ms: +fiftyTurnsMs.toFixed(2),
  ms_per_warm_turn: +(fiftyTurnsMs / 50).toFixed(3),
  abort_to_settled_ms: +abortMs.toFixed(2),
}));
"""
    out = subprocess.check_output(
        [node, "--no-warnings", "--experimental-sqlite", "--experimental-strip-types", "--input-type=module", "-e", script],
        cwd=str(REPO_ROOT),
        text=True,
    )
    return json.loads(out.strip())


def main() -> None:
    lazy_codex = _measure_node_import_rss('await import("@botiverse/oar/runtimes/codex")')
    lazy_dsh = _measure_node_import_rss('await import("@botiverse/oar/runtimes/dsh")')
    root_barrel = _measure_node_import_rss('await import("@botiverse/oar")')
    hub_stats = _measure_scripted_hub()

    node = shutil.which("node")
    assert node
    t0 = time.perf_counter()
    for _ in range(10):
        subprocess.run([node, "-e", "process.exit(0)"], check=True, stdout=subprocess.DEVNULL)
    oneshot_10_ms = (time.perf_counter() - t0) * 1000.0

    with tempfile.TemporaryDirectory(prefix="oar-bench-") as tmp:
        client = OarSessionClient(runtime_dir=Path(tmp), idle_ms=30_000)
        try:
            t_cold0 = time.perf_counter()
            client.health()
            cold_daemon_ms = (time.perf_counter() - t_cold0) * 1000.0

            t_warm0 = time.perf_counter()
            for _ in range(100):
                client.health()
            warm_100_ms = (time.perf_counter() - t_warm0) * 1000.0
            client.shutdown()
        finally:
            client.close_transport()

    report = {
        "schema_version": "loopx_oar_r1_benchmark_v0",
        "import_footprint": {
            "lazy_codex": lazy_codex,
            "lazy_dsh": lazy_dsh,
            "root_barrel": root_barrel,
        },
        "ipc_latency": {
            "oneshot_node_spawn_ms_per_call": round(oneshot_10_ms / 10.0, 2),
            "daemon_cold_start_ms": round(cold_daemon_ms, 2),
            "keepalive_warm_100_rpc_ms": round(warm_100_ms, 2),
            "keepalive_warm_ms_per_rpc": round(warm_100_ms / 100.0, 3),
        },
        "session_hub": hub_stats,
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
