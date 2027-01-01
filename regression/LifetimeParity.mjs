// Storage is a prototype. Identity, retirement, migration and binding decisions
// use the production TS owners. No production path loads Lean.
import { DatabaseSync } from "node:sqlite";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";
import { EffectRuntimeRequestError } from "../loopx/control_plane/effect_runtime_errors.ts";
import { migrateGoalActivationMetadata } from "../loopx/control_plane/goals/activation_migration.ts";
import { projectGoalBindingMatch } from "../loopx/control_plane/goals/goal_instance_identity.ts";
import { registryLifetimeTransition } from "../loopx/control_plane/goals/registry_lifetime.ts";

const commit = `INSERT INTO audit
  SELECT lifetime, ? FROM goal WHERE present AND lifetime = ?
    AND json_extract(metadata, '$.goal_instance_id') = ?
  ON CONFLICT(lifetime, effect) DO NOTHING`;
if (process.argv[2] === "interrupt") {
  const db = new DatabaseSync(process.argv[3]);
  db.exec("BEGIN IMMEDIATE");
  assert.equal(db.prepare(commit).run(99, 0, process.argv[4]).changes, 1);
  process.kill(process.pid, "SIGKILL");
}

const dir = mkdtempSync(join(tmpdir(), "lifetime-"));
const model = readFileSync(new URL("Lifetime.lean", import.meta.url), "utf8") + "\nopen Lifetime\n";
const proofs = [];
const check = claim => proofs.push(`example : ${claim} := by decide`);
const pairs = rows => "[" + rows.map(r => `(${r.lifetime},${r.effect})`).join(",") + "]";
const opt = n => n === undefined ? "none" : `(some ${n})`;
const inst = g => opt(g.goal_instance_id && BigInt("0x" + g.goal_instance_id.slice(6)));
function observation({goal, watermark, rows = [], duplicate = false}) {
  const p = goal.provenance;
  const stamp = p ? `(some (${inst(p)}, ${opt(p.lifetime)}))` : "none";
  return `(Observation.mk ${inst(goal)} ${opt(goal.lifetime)} ${stamp} ${opt(watermark)} ${duplicate} ${pairs(rows)})`;
}

function plan({goal, watermark, duplicate}, projection) {
  const goals = [{id: "g", ...goal}];
  if (duplicate) goals.push({id: "g", goal_instance_id: "ginst_" + "b".repeat(32)});
  const registries = [{path: "source", payload: {goals,
    goal_lifetimes: watermark === undefined ? {} : {g: watermark}}}];
  if (projection) registries.push({path: "shared", payload: {goals: [
    {id: "g", source_registry: "source", ...projection},
  ]}});
  return migrateGoalActivationMetadata({registries}).registries;
}

function compare(source, projection, projectionLegacy = true) {
  let outcome;
  try {
    const [a, b] = plan(source, projectionLegacy ? {...projection, status: "paused"} : projection);
    if (projectionLegacy) assert.equal(b.changes[0].activation.state, "stopped");
    else assert.deepEqual(b.changes, []);
    const state = a.changes[0]?.activation.state;
    if (source.goal.activation_state) assert.equal(state, "active");
    else if (a.changes.length) assert.equal(state, "stopped");
    outcome = state === "stopped" ? "join" : "detach";
  } catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
    outcome = "reject";
  }
  check(`joinProjection ${observation(source)} ${observation({goal: projection})} ${projectionLegacy} = .${outcome}`);
  const binding = projectGoalBindingMatch({binding_owner: "global_projection",
    authority: {kind: "present", goal: {goal_id: "g", ...source.goal}},
    binding: {goal_id: "g", ...projection}});
  assert.equal(binding.mode, "observe_only");
  check(`bindingKind ${inst(source.goal)} ${inst(projection)} = "${binding.kind}"`);
}

function fileStore(path) {
  function save(state) {
    writeFileSync(path + ".tmp", JSON.stringify(state));
    renameSync(path + ".tmp", path);
  }
  function read() {
    const s = JSON.parse(readFileSync(path, "utf8"));
    return {...s, visible: s.rows.filter(r => s.present && r.lifetime === s.watermark)};
  }
  return {path, save, read, update(change) {
    const {visible, ...s} = read();
    const next = change(s);
    if (next) save(next);
  }, append(ticket, effect) {
    this.update(s => {
      const lifetime = ticket.lifetime;
      if (s.present && s.watermark === lifetime && ticket.goal_instance_id === s.goal.goal_instance_id
          && !s.rows.some(r => r.lifetime === lifetime && r.effect === effect)) {
        return {...s, rows: [{lifetime, effect}, ...s.rows]};
      }
    });
  }};
}

function sqliteStore(path) {
  function open(action, readOnly = false) {
    const db = new DatabaseSync(path, {readOnly});
    try { return action(db); } finally { db.close(); }
  }
  open(db => db.exec(`CREATE TABLE goal(lifetime INTEGER NOT NULL, present INTEGER NOT NULL, metadata TEXT);
    CREATE TABLE audit(lifetime INTEGER NOT NULL, effect INTEGER NOT NULL,
      PRIMARY KEY(lifetime,effect));`));
  function snapshot(db) {
    const {lifetime, present, metadata} = db.prepare("SELECT * FROM goal").get();
    const rows = db.prepare("SELECT * FROM audit ORDER BY rowid DESC").all();
    const visible = db.prepare(`SELECT audit.* FROM audit JOIN goal USING(lifetime)
      WHERE present ORDER BY audit.rowid DESC`).all();
    return {watermark: lifetime, present: Boolean(present), goal: JSON.parse(metadata), rows, visible};
  }
  return {path, read: () => open(snapshot, true),
    save: s => open(db => {
      db.exec("DELETE FROM goal");
      db.prepare("INSERT INTO goal VALUES (?,1,?)").run(s.watermark, JSON.stringify(s.goal));
    }),
    update: change => open(db => {
      db.exec("BEGIN IMMEDIATE");
      const next = change(snapshot(db));
      if (next) db.prepare("UPDATE goal SET lifetime=?, present=?, metadata=?")
        .run(next.watermark, Number(next.present), JSON.stringify(next.goal));
      db.exec("COMMIT");
    }),
    append: (ticket, key) => open(db => db.prepare(commit).run(key, ticket.lifetime, ticket.goal_instance_id)),
  };
}

const other = "ginst_" + "a".repeat(32);
const stamp = {goal_instance_id: other, lifetime: 0};
// Fixed vectors for (source, g, generation), independent of the reopened result.
const seeds = ["8e333f3e2a233fb367d54d14b465e952", "58f23de3a44e5dd07845d81ef117284f",
  "1a04377552de4466ef830269bcb10c55"].map(hex => BigInt("0x" + hex));
function transition(s, operation) {
  const current = {...s.goal, source: "source", present: s.present, watermark: s.watermark};
  return registryLifetimeTransition({goal_id: "g", operation, current, ticket: current});
}

function upgrade(store) {
  const before = store.read();
  const bytes = readFileSync(store.path);
  let rejected = false;
  try {
    store.update(s => {
      plan(s);
      const pair = transition(s, "activate");
      if (s.goal.goal_instance_id === undefined || s.goal.lifetime === undefined) {
        return {...s, goal: {...s.goal, ...pair}};
      }
    });
  } catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
    rejected = true;
  }
  const after = store.read();
  if (rejected || (before.goal.goal_instance_id !== undefined && before.goal.lifetime !== undefined)) {
    assert.deepEqual(readFileSync(store.path), bytes);
  }
  const result = rejected ? "none" : `some ${observation(after)}`;
  check(`upgradeLegacy ${observation(before)} ${seeds[before.watermark]} = ${result}`);
  return after;
}

function exercise(store, sqlite) {
  const initial = {present: true, watermark: 0, rows: []};
  for (const goal of [{...stamp, provenance: {...stamp, lifetime: 1}}, {lifetime: 1},
                      {provenance: stamp}, {goal_instance_id: other}, {lifetime: 0}, {}]) {
    const legacy = {...initial, goal};
    store.save(legacy);
    const bytes = readFileSync(store.path);
    check(`readHistorical ${observation(legacy)} = ${observation(store.read())}`);
    assert.deepEqual(readFileSync(store.path), bytes);
    const first = upgrade(store);
    assert.deepEqual(upgrade(store), first);
  }
  const tickets = [store.read().goal];
  const commands = [];
  function observe() {
    const {watermark, present, rows, visible} = store.read();
    check(`let s := ([${commands}] : List Command).foldl run {}
      s = Store.mk ${watermark} ${present} ${pairs(rows)} ∧ visible s = ${pairs(visible)}`);
  }
  if (sqlite) {
    const interrupted = spawnSync(process.execPath, [fileURLToPath(import.meta.url), "interrupt",
      store.path, tickets[0].goal_instance_id]);
    assert.equal(interrupted.signal, "SIGKILL");
    commands.push(".crash");
  }
  observe();
  for (const cmd of [[0,1], [0,1], "delete", [0,2], "create", [0,2], [1,1],
                     [0,1], [1,1], "delete", "delete", "create", [2,1], [1,2]]) {
    if (cmd === "delete") {
      store.update(s => s.present && {...s, ...transition(s, "retire"), present: false, goal: {}});
      commands.push(".delete");
    } else if (cmd === "create") {
      store.update(s => ({...s, present: true}));
      const current = upgrade(store);
      compare(current, tickets.at(-1));
      tickets.push(current.goal);
      commands.push(".create");
    } else {
      const [ticket, key] = cmd;
      store.append(tickets[ticket], key);
      commands.push(`.commit ${ticket} ${key}`);
    }
    observe();
  }
}

function lean(input) {
  const result = spawnSync("lean", ["-DwarningAsError=true", "--stdin"],
    {input: model + input, encoding: "utf8"});
  if (result.error) throw result.error;
  return result;
}
try {
  exercise(fileStore(join(dir, "test.json")), false);
  exercise(sqliteStore(join(dir, "test.db")), true);
  const id = {goal_instance_id: other};
  for (const goal of [{}, id, {lifetime: 0}, stamp, {...stamp, lifetime: 1}, {provenance: stamp}]) {
    for (const projection of [{}, id, {lifetime: 0}, stamp]) compare({goal}, projection);
  }
  const recreated = {...stamp, goal_instance_id: "ginst_" + "b".repeat(32)};
  compare({goal: recreated}, stamp);
  compare({goal: {...stamp, provenance: recreated}}, stamp);
  compare({goal: stamp, watermark: 1}, stamp);
  compare({goal: stamp, duplicate: true}, stamp);
  compare({goal: {...stamp, provenance: {...stamp, lifetime: 1}}}, stamp);
  const pending = {goal: {activation_state: "active"}};
  compare(pending, {provenance: stamp});
  compare(pending, {provenance: stamp, status: "active",
    activation: {schema_version: "loopx_goal_activation_v1", state: "stopped"}}, false);
  const result = lean(proofs.join("\n"));
  assert.equal(result.status, 0, result.stdout + result.stderr);
  for (const lie of ["joinProjection {} {inst := some 1} false = .detach",
                     "joinProjection {} {inst := some 1, life := some 0} true = .detach",
                     "joinProjection {life := some 0, watermark := some 1} {life := some 0} false = .join"]) {
    const failed = lean(`example : ${lie} := by decide`);
    assert.equal(failed.status, 1);
    assert.match(failed.stdout, /is false/);
  }
  console.log(`Lean verified ${proofs.length} File, SQLite and production TS observations; 3 controls rejected.`);
} finally {
  rmSync(dir, { recursive: true, force: true });
}
