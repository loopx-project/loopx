// Executable storage specification only. The production ledger still uses
// Goal IDs. This fixture tests the proposed transaction before migration.
import { DatabaseSync } from "node:sqlite";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";

const commit = `INSERT INTO audit
  SELECT lifetime, ? FROM goal WHERE present AND lifetime = ?
  ON CONFLICT(lifetime, effect) DO NOTHING`;
if (process.argv[2] === "interrupt") {
  const db = new DatabaseSync(process.argv[3]);
  db.exec("BEGIN IMMEDIATE");
  assert.equal(db.prepare(commit).run(99, 0).changes, 1);
  process.kill(process.pid, "SIGKILL");
}

const dir = mkdtempSync(join(tmpdir(), "lifetime-"));
const path = join(dir, "test.db");
const db = new DatabaseSync(path);
const proofs = [readFileSync(new URL("Lifetime.lean", import.meta.url), "utf8"), "open Lifetime"];
const pairs = rows => "[" + rows.map(r => `(${r.lifetime},${r.effect})`).join(",") + "]";
try {
  db.exec(`CREATE TABLE goal(lifetime INTEGER NOT NULL, present INTEGER NOT NULL);
    INSERT INTO goal VALUES (0,1);
    CREATE TABLE audit(lifetime INTEGER NOT NULL, effect INTEGER NOT NULL,
      PRIMARY KEY(lifetime,effect));`);
  const interrupted = spawnSync(process.execPath, [fileURLToPath(import.meta.url), "interrupt", path]);
  assert.equal(interrupted.signal, "SIGKILL");
  const commands = [".crash"];
  const append = db.prepare(commit);
  function observe() {
    const { lifetime, present } = db.prepare("SELECT * FROM goal").get();
    const history = db.prepare("SELECT * FROM audit ORDER BY rowid DESC").all();
    const visible = db.prepare(`SELECT audit.* FROM audit JOIN goal USING(lifetime)
      WHERE present ORDER BY audit.rowid DESC`).all();
    proofs.push(`example : let s := ([${commands}] : List Command).foldl run {}
      s = Store.mk ${lifetime} ${Boolean(present)} ${pairs(history)} ∧
      visible s = ${pairs(visible)} := by decide`);
  }
  observe();
  // Commit before retirement, retry after lost acknowledgement, retire,
  // attempt while absent, recreate, then race old and new tickets in both orders.
  for (const cmd of [[0,1], [0,1], "delete", [0,2], "create", [0,2], [1,1],
                     [0,1], [1,1], "delete", "delete", "create", [2,1], [1,2]]) {
    if (cmd === "delete") {
      db.exec("UPDATE goal SET present=0, lifetime=lifetime+1 WHERE present");
      commands.push(".delete");
    } else if (cmd === "create") {
      db.exec("UPDATE goal SET present=1");
      commands.push(".create");
    } else {
      const [ticket, key] = cmd;
      append.run(key, ticket);
      commands.push(`.commit ${ticket} ${key}`);
    }
    observe();
  }
  const result = spawnSync("lean", ["-DwarningAsError=true", "--stdin"],
    { input: proofs.join("\n"), encoding: "utf8" });
  if (result.error) throw result.error;
  assert.equal(result.status, 0, result.stdout + result.stderr);
  console.log(`Lean verified ${commands.length} SQLite lifetime observations.`);
} finally {
  db.close();
  rmSync(dir, { recursive: true, force: true });
}
