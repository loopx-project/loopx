"""Run the real Turn CLI in a disposable process, stopping at a named IO boundary."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys

from loopx.cli import main
from loopx.cli_commands import turn_run_once
from loopx.control_plane.turn_driver import executor


def detached_write(root, args, kwargs):
    import time
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected

    (root / "child-ready").touch()
    for _ in range(1500):
        if (root / "release-child").exists():
            break
        time.sleep(0.02)
    else:
        return
    try:
        turn_run_once.refresh_state_run(*args, **kwargs)
        outcome = "published"
    except FirstPartyHostRuntimeRejected as exc:
        outcome = exc.code
    pending = root / "child-pending"
    pending.write_text(outcome)
    pending.rename(root / "child-result")


def run():
    root = Path(os.environ["FAULT_ROOT"])
    boundary = os.environ.get("FAULT_BOUNDARY")

    def pause():
        (root / "paused").write_text(boundary)
        os.kill(os.getpid(), signal.SIGSTOP)

    if boundary in {"spend_native_prepared", "spend_native_indexed"}:
        # Only the disposable CLI owns this stdio writer. Crash at the
        # receipt rename on either side of the business index append.
        hook = root / "crash.mjs"
        hook.write_text("""
import fs from "node:fs/promises";
import {syncBuiltinESMExports} from "node:module";
const rename = fs.rename;
fs.rename = async (from, to) => {
  const receipt = to.includes("/.transactions/quota-spend/") && to.endsWith(".json");
  const status = receipt ? JSON.parse(await fs.readFile(from, "utf8")).status : null;
  const prepared = process.env.FAULT_BOUNDARY === "spend_native_prepared";
  if (prepared || status !== "committed") await rename(from, to);
  if (status === (prepared ? "prepared" : "committed")) {
    await fs.writeFile(process.env.FAULT_ROOT + "/native-cut", to);
    process.kill(process.pid, "SIGKILL");
  }
};
syncBuiltinESMExports();
""")
        os.environ.update(LOOPX_EFFECT_RUNTIME_TRANSPORT="stdio", NODE_OPTIONS=f"--import={hook.as_uri()}")

        from loopx.control_plane.runtime.stdio_transport import EffectRuntimeStdio

        exchange = EffectRuntimeStdio.exchange

        def stop_on_crash(pipe, *args, **kwargs):
            try:
                return exchange(pipe, *args, **kwargs)
            except EOFError:
                if (root / "native-cut").exists():
                    pause()  # No automatic transport retry before the parent dies.
                raise

        EffectRuntimeStdio.exchange = stop_on_crash

    def observe_provider(provider, step):
        def observed(*args, **kwargs):
            if kwargs.get("dry_run") or kwargs.get("execute") is False:
                return provider(*args, **kwargs)
            if boundary == "revoked_detached" and step == "writeback":
                from multiprocessing import get_context

                get_context("spawn").Process(target=detached_write, args=(root, args, kwargs)).start()
                pause()
            if boundary == step + "_before_effect":
                pause()
            runtime = kwargs["runtime_root_override"] if step == "writeback" else args[0]["runtime_root"]
            index = Path(runtime) / "goals" / kwargs["goal_id"] / "runs" / "index.jsonl"
            before = index.read_bytes() if index.exists() else b""
            request = {"requested_slots": kwargs["slots"]} if step == "spend" else {}
            result = provider(*args, **kwargs)
            after = index.read_bytes() if index.exists() else b""
            assert after.startswith(before)
            appended = [json.loads(line) for line in after[len(before):].splitlines()]
            with (root / "provider-io.jsonl").open("a") as stream:
                stream.write(json.dumps({"step": step, "rows": appended, **request}) + "\n")
            return result
        return observed

    write_journal = executor._write_journal
    append_event = turn_run_once.append_cli_rollout_event

    def checkpoint(path, journal, **kwargs):
        phases = journal.get("completed_phases", [])
        before = (
            boundary == "writeback" and phases == ["host_execute", "typed_result", "validation", "durable_writeback"]
            or boundary == "spend" and phases == ["host_execute", "typed_result", "validation", "durable_writeback", "quota_spend"]
        )
        if before:
            pause()
        write_journal(path, journal, **kwargs)
        if (
            boundary == "intent" and journal.get("host_attempt_count") == 1 and not phases
            or boundary == "result" and phases == ["host_execute", "typed_result"]
            or boundary == "receipt" and journal.get("status") == "committed"
        ):
            pause()

    def rollout(payload, **kwargs):
        step = {"refresh_state": "writeback", "quota_spend": "spend"}.get(kwargs.get("event_kind"))
        if step and boundary == step + "_run_only":
            pause()
        return append_event(payload, **kwargs)

    if boundary and boundary.startswith("revoked_native_"):
        from loopx.control_plane.quota import spend_commit

        dispatch = spend_commit.effect_runtime_result

        def split_dispatch(method, params, **kwargs):
            if method == "quota.spend.commit" and params.get("execute"):
                child = subprocess.Popen(
                    ["node", "--input-type=module", "-e", NATIVE_SPEND],
                    stdin=subprocess.PIPE, text=True,
                )
                child.stdin.write(json.dumps(params))
                child.stdin.close()
                pause()
                raise AssertionError("expected parent termination")
            return dispatch(method, params, **kwargs)

        spend_commit.effect_runtime_result = split_dispatch
    if boundary == "before_prepare":
        # After the Host-level admission but before the first effect.
        settle = executor.execute_turn_driver_settlement

        def paused_settlement(*args, **kwargs):
            pause()
            return settle(*args, **kwargs)

        executor.execute_turn_driver_settlement = paused_settlement
    executor._write_journal = checkpoint
    turn_run_once.refresh_state_run = observe_provider(turn_run_once.refresh_state_run, "writeback")
    turn_run_once.spend_quota_slot = observe_provider(turn_run_once.spend_quota_slot, "spend")
    turn_run_once.append_cli_rollout_event = rollout
    return main(sys.argv[1:])


NATIVE_SPEND = """
import {existsSync, readFileSync, renameSync, writeFileSync} from "node:fs";
import {setTimeout as delay} from "node:timers/promises";
import {evaluateQuotaSpendCommit} from "./loopx/control_plane/quota/spend_commit.ts";

const root = process.env.FAULT_ROOT;
const request = JSON.parse(readFileSync(0, "utf8"));
const deadline = Date.now() + 30000;
while (!existsSync(root + "/go")) {
  if (Date.now() > deadline) process.exit(1);
  await delay(10);
}
let status;
try {
  status = (await evaluateQuotaSpendCommit(request)).status;
} catch (error) {
  status = error.code ?? error.message;
}
writeFileSync(root + "/pending", status);
renameSync(root + "/pending", root + "/native");
"""


if __name__ == "__main__":
    raise SystemExit(run())
