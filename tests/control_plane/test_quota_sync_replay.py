"""Exercise the returned settlement command with an index sync failure."""

import json
import os
import shlex
import subprocess
import sys
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest
from test_quota_authority_settlement_journey import (
    _execute,
    _guard,
    _refresh,
    cli,
    rollout_event_log_path,
)

from loopx import cli_rollout
from loopx.cli_commands import turn_settlement_probes as probes
from loopx.cli_rollout import append_cli_rollout_event
from loopx.control_plane.quota import settlement


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("missing", [False, True])
def test_turn_retry_requires_index_sync(tmp_path, provider, missing):
    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    code, refresh = _refresh(
        project, runtime, registry, "--delivery-boundary", "in_flight_continuation"
    )
    assert code == 0
    command = refresh["settlement_owed"]["command"]
    binding = runtime, registry, refresh["settlement_identity"], refresh.get("goal_ref")
    ordinary = _probe(*binding)["kind"]
    strict = _probe(*binding, strict=True)["kind"]
    assert ordinary == "absent"
    assert strict == "unknown"
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    index = log.parent / "runs" / "index.jsonl"
    pre_debit = index.read_bytes()
    assert _execute(command, project, runtime, registry)[0] == 0
    retained = log.read_bytes()
    receipt = next(row for row in map(json.loads, retained.splitlines()) if row["event_kind"] == "quota_spend")
    if missing:
        rows = retained.splitlines(keepends=True)
        retained = b"".join(
            line for line in rows if json.loads(line)["event_kind"] != "quota_spend"
        )
        assert len(retained) < len(log.read_bytes())
        log.write_bytes(retained)
    before = index.read_bytes()
    if not missing:
        # Losing both locators cannot downgrade a native debit to index-only replay.
        rows = [json.loads(line) for line in before.splitlines()]
        debit, = (row for row in rows if row["classification"] == "quota_slot_spent")
        del debit["effect_ref"], debit["quota_spend_commit"]
        damaged = b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        index.write_bytes(damaged)
        assert _probe(*binding, strict=True)["kind"] == "unknown"
        assert _execute(command, project, runtime, registry)[0] != 0
        assert index.read_bytes() == damaged and log.read_bytes() == retained
        index.write_bytes(before)
        assert _probe(*binding)["kind"] == "committed"
        assert _probe(*binding, strict=True)["kind"] == "committed"
    probe = tmp_path / "fail-sync.mjs"
    marker = tmp_path / "observed"
    probe.write_text(
        r"""
import { dirname, join } from "node:path";
import fs from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
const open = fs.open;
fs.open = async (path, ...args) => {
  const handle = await open(path, ...args);
  const index = process.env.TEST_SPEND_INDEX;
  const runs = dirname(index);
  const stage = path === index ? "file" : path === runs ? "directory"
    : path === join(runs, ".transactions", "quota-spend") ? "receipt" : null;
  if (stage) {
    const sync = handle.sync.bind(handle);
    handle.sync = async () => {
      const failed = stage === process.env.TEST_FAIL_SYNC;
      if (!failed) await sync();
      await fs.appendFile(process.env.TEST_SYNC_OBSERVED, (failed ? "failed-" : "") + stage + "\n");
      if (failed) throw Object.assign(new Error("sync failed"), {code: "EIO"});
    };
  }
  return handle;
};
syncBuiltinESMExports();
""",
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "LOOPX_USAGE_PING": "0",
        "LOOPX_EFFECT_RUNTIME_TRANSPORT": "stdio",
        "PYTHONPATH": str(cli.REPO_ROOT),
        "NODE_OPTIONS": "--import=" + probe.as_uri(),
        "TEST_SPEND_INDEX": str(index),
        "TEST_FAIL_SYNC": "file",
        "TEST_SYNC_OBSERVED": str(marker),
    }
    failed = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            *shlex.split(command)[1:],
        ],
        cwd=project,
        capture_output=True,
        timeout=60,
        env=env,
    )
    assert failed.returncode != 0
    assert "failed-file" in marker.read_text().splitlines(), failed.stderr[:300]
    assert log.read_bytes() == retained
    assert index.read_bytes() == before
    resolver_marker = tmp_path / "resolver-sync"
    args = [sys.executable, __file__, str(runtime), str(registry),
            json.dumps(refresh["settlement_identity"]), json.dumps(receipt.get("goal_ref"))]
    # Reading the receipt must never sync an index or promote a transaction.
    observation = subprocess.run(
        [*args, "observe"], cwd=project, capture_output=True, check=True, timeout=60,
        env={**env, "TEST_SYNC_OBSERVED": str(resolver_marker)},
    )
    assert json.loads(observation.stdout) is True
    assert not resolver_marker.exists() and log.read_bytes() == retained
    # A separate process gives each attempt a dedicated stdio runtime.
    trace = []
    stages = ["file", "directory", "receipt"]
    for fail in (*stages, ""):
        result = subprocess.run(
            args, cwd=project, capture_output=True, text=True, check=True, timeout=60,
            env={**env, "TEST_SYNC_OBSERVED": str(resolver_marker), "TEST_FAIL_SYNC": fail},
        )
        kind = json.loads(result.stdout)["kind"]
        assert kind == ("unknown" if fail else "committed")
        events = resolver_marker.read_text().splitlines()
        resolver_marker.unlink()
        if fail:
            assert log.read_bytes() == retained
            assert events == stages[:stages.index(fail)] + ["failed-" + fail]
            events.pop()
        else:
            assert events == stages
        trace.extend(["retry", *events])
        if kind == "committed":
            trace.append("ack")
        assert index.read_bytes() == before
    assert _execute(command, project, runtime, registry)[0] == 0
    assert index.read_bytes() == before
    assert sum(row["event_kind"] == "quota_spend" for row in map(json.loads, log.read_bytes().splitlines())) == 1

    # A receipt alone must never authorize re-execution as an absent debit.
    complete = log.read_bytes()
    assert pre_debit != before
    index.write_bytes(pre_debit)
    receipt_only = _probe(*binding)["kind"]
    assert receipt_only == "unknown"
    assert log.read_bytes() == complete and index.read_bytes() == pre_debit
    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") == "1":
        model = cli.REPO_ROOT / "regression" / "QuotaDurability.lean"
        steps = ", ".join("." + event for event in trace)
        # Project observations only. The oracle does not read the implementation.
        probes_at_cut = [(True, False, ordinary), (False, False, strict), (True, True, receipt_only)]
        examples = "".join(
            f"example : SpendProbe.absent {str(normal).lower()} true true false "
            f"{str(has_receipt).lower()} = {str(observed == 'absent').lower()} := by decide\n"
            for normal, has_receipt, observed in probes_at_cut
        )
        subprocess.run(
            ["lean", "-DwarningAsError=true", "--stdin"], check=True, text=True, timeout=90,
            input=model.read_text() + "\nopen IndexSync\n"
            + f"example : check {{}} [{steps}] = true := by decide\n" + examples,
        )


def _probe(runtime, registry, identity, goal_ref, *, strict=False, observe=False):
    bound = probes.resolve_turn_settlement_identity(
        {"settlement_plan": {"identity": identity}}, goal_id=cli.GOAL_ID,
        agent_id=cli.AGENT_ID, selected_todo={"todo_id": cli.TODO_ID},
    )
    scope = dict(goal_id=cli.GOAL_ID, registry_path=registry, runtime_root=runtime,
                 goal_ref=goal_ref, settlement_identity=bound)
    effect = bound.effect_id + "#quota_spend"
    if observe:
        return probes.read_original_settlement(
            runtime_root=runtime, registry_path=registry, goal_ref=goal_ref,
            settlement_identity=bound, confirm_spend_ref=effect,
        ).spend_run is not None
    resolve = probes.build_turn_settlement_resolvers(
        **scope, selected_todo={"todo_id": cli.TODO_ID},
        require_effect_ref=partial(probes.require_settlement_effect_ref, settlement_identity=bound),
        append_settlement_event=partial(
            probes.append_turn_settlement_event, **scope, runtime_root_arg=str(runtime),
            append_cli_rollout_event=append_cli_rollout_event,
        ),
        finish_explore_delivery=lambda result: result, spend_confirmation_only=strict,
    )[2]
    with patch.object(settlement, "effect_runtime_result", wraps=settlement.effect_runtime_result) as calls:
        outcome = resolve(effect)
    reads = [c for c in calls.call_args_list if c.args[0] == "quota.settlement.read"]
    assert len(reads) == 1, len(reads)
    return outcome


@pytest.mark.skipif(os.name != "posix", reason="isolated stdio process interruption")
@pytest.mark.parametrize("provider,route,recreated", [
    (provider, route, False)
    for provider in ("file", "sqlite") for route in ("command", "ordinary", "strict")
] + [("file", "ordinary", True)])
def test_indexed_turn_promotes_before_publication(tmp_path, provider, route, recreated):
    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    if recreated:
        from test_turn_interruption_recovery import cycle_authority

        cycle_authority(registry, runtime, cli.GOAL_ID, recreate=True)
    assert _guard(project, runtime, registry)[0] == 0
    code, refresh = _refresh(
        project, runtime, registry, "--delivery-boundary", "in_flight_continuation"
    )
    assert code == 0
    command = refresh["settlement_owed"]["command"]
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    index = log.parent / "runs" / "index.jsonl"
    hook = tmp_path / "cut.mjs"
    hook.write_text("""
import fs from "node:fs/promises";
import { syncBuiltinESMExports } from "node:module";
const rename = fs.rename;
fs.rename = async (from, to) => {
  if (to.includes("/.transactions/quota-spend/") && to.endsWith(".json") &&
      JSON.parse(await fs.readFile(from, "utf8")).status === "committed") process.exit(74);
  return rename(from, to);
};
syncBuiltinESMExports();
""")
    argv = [sys.executable, "-m", "loopx.cli", "--format", "json", *shlex.split(command)[1:]]
    env = {**os.environ, "LOOPX_USAGE_PING": "0", "LOOPX_EFFECT_RUNTIME_TRANSPORT": "stdio",
           "PYTHONPATH": str(cli.REPO_ROOT), "NODE_OPTIONS": "--import=" + hook.as_uri()}
    cut = subprocess.run(argv, cwd=project, capture_output=True, timeout=60, env=env)
    assert cut.returncode != 0
    tx, = (index.parent / ".transactions" / "quota-spend").glob("*.json")
    prepared = json.loads(tx.read_bytes())
    assert prepared["status"] == "prepared"
    before = index.read_bytes()
    assert cli._spend_run_count(runtime) == 1

    def count():
        return sum(row["event_kind"] == "quota_spend" for row in map(json.loads, log.read_bytes().splitlines()))

    assert count() == 0
    # Interrupt the repair at exactly the same boundary.
    assert subprocess.run(argv, cwd=project, capture_output=True, timeout=60, env=env).returncode != 0
    assert index.read_bytes() == before and json.loads(tx.read_bytes()) == prepared and count() == 0

    # A lost Chat reply may observe this exact transaction. Only active
    # recovery may finish it, even if the index already contains the debit.
    snapshot = tx.read_bytes(), before, log.read_bytes()
    with pytest.raises(settlement.MalformedSettlementStateError):
        _probe(runtime, registry, refresh["settlement_identity"], refresh.get("goal_ref"), observe=True)
    assert (tx.read_bytes(), index.read_bytes(), log.read_bytes()) == snapshot

    def recover():
        if route == "command":
            return _execute(command, project, runtime, registry)[0] == 0
        return _probe(runtime, registry, refresh["settlement_identity"], refresh.get("goal_ref"),
                      strict=route == "strict")["kind"] == "committed"

    markdown = Path(prepared["markdown_path"])
    original = markdown.read_bytes()
    markdown.write_bytes(b"different transaction")
    assert not recover()
    assert index.read_bytes() == before and json.loads(tx.read_bytes()) == prepared and count() == 0
    markdown.write_bytes(original)

    append = cli_rollout.append_rollout_event_once
    committed = {**prepared, "status": "committed"}

    def publish(*args, **kwargs):
        assert json.loads(tx.read_bytes()) == committed
        return append(*args, **kwargs)

    with patch.object(cli_rollout, "append_rollout_event_once", side_effect=publish) as writes:
        assert recover()
        assert recover()
        assert writes.call_count == 1
    assert json.loads(tx.read_bytes()) == committed
    assert count() == 1 and index.read_bytes() == before


if __name__ == "__main__":
    print(json.dumps(_probe(Path(sys.argv[1]), Path(sys.argv[2]), json.loads(sys.argv[3]), json.loads(sys.argv[4]),
                            observe=sys.argv[5:] == ["observe"])))
