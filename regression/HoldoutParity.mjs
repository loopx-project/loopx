import assert from "node:assert/strict";
import {execFileSync, spawnSync} from "node:child_process";
import {createHash} from "node:crypto";
import {existsSync, lstatSync, readdirSync, readFileSync, realpathSync} from "node:fs";
import {chmod, mkdir, mkdtemp, readFile, rm, symlink, writeFile} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join, relative, isAbsolute} from "node:path";
import {freezeOutOfTreeSealedHoldout} from "../loopx/control_plane/verify_tree/leaf_runner.ts";
import {freezeOutOfTreeSeal, verifyOutOfTreeSeal, releaseOutOfTreeSeal}
  from "../loopx/control_plane/verify_tree/out_of_tree_seal.ts";
import {runAdaptivePairedLeaf} from "../loopx/control_plane/verify_tree/paired_abba.ts";
import {bootstrapAcceptanceTree, evaluateAcceptanceTree} from "../loopx/control_plane/goals/acceptance_tree.ts";
import {runAcceptanceTreeLeaves} from "../loopx/control_plane/goals/acceptance_tree_runner.ts";

const root = await mkdtemp(join(tmpdir(), "loopx-sample-"));
const workspaceRoot = join(root, "candidate");
const sourceRoot = join(root, "source");
const checks = [], extraSealedRoots = [];
let manifest;
const sha256 = buf => createHash("sha256").update(buf).digest("hex");
function auditDir(m, solver) {
  const dir = realpathSync(m.sealed_root), mp = join(dir, ".seal_manifest.json");
  const mSt = existsSync(mp) ? lstatSync(mp) : null;
  const mPresent = Boolean(mSt && !mSt.isSymbolicLink() && mSt.isFile());
  let mMatch = false;
  if (mPresent) try {
    const d = JSON.parse(readFileSync(mp, "utf8"));
    mMatch = d.seal_digest === m.seal_digest && d.seal_id === m.seal_id;
  } catch {}
  const outside = ![relative(dir, realpathSync(solver)), relative(realpathSync(solver), dir)]
    .some(r => r === "" || (!r.startsWith("..") && !isAbsolute(r)));
  const exp = new Map(m.files.map(f => [f.relative_path, f]));
  let extraFiles = 0, extraDirs = 0, symlinks = 0;
  const seen = new Map();
  const walk = (abs, pre) => {
    for (const e of readdirSync(abs)) {
      const rel = pre ? `${pre}/${e}` : e, fp = join(abs, e), st = lstatSync(fp);
      if (st.isSymbolicLink()) symlinks++;
      else if (st.isDirectory()) { extraDirs++; walk(fp, rel); }
      else if (rel !== ".seal_manifest.json") exp.has(rel) ? seen.set(rel, st) : extraFiles++;
    }
  };
  walk(dir, "");
  const files = m.files.map(f => {
    const st = seen.get(f.relative_path), fp = join(dir, f.relative_path);
    return !st ? "⟨false,false,false,false⟩"
      : `⟨${(st.mode & 0o222) === 0},${st.isFile()},${st.size === f.size_bytes},${sha256(readFileSync(fp)) === f.sha256}⟩`;
  });
  return `⟨${mPresent},${mMatch},${Boolean(mPresent && (mSt.mode & 0o222) === 0)},${(lstatSync(dir).mode & 0o222) === 0},${outside},${extraFiles},${extraDirs},${symlinks},[${files.join(",")}]⟩`;
}
try {
  await mkdir(workspaceRoot);
  await mkdir(sourceRoot);
  await writeFile(join(sourceRoot, "sample"), "fixed");
  manifest = freezeOutOfTreeSealedHoldout({
    sealId: "fixed", sourceRoot, relativePaths: ["sample"],
    sealDestinationRoot: join(root, "sealed"), solverWritableRoot: workspaceRoot,
  });
  const ref = manifest.seal_digest;
  const command = [process.execPath, "-e", "console.log(5)"];
  const cases = ["plain", "valid", "missing", "other"];
  for (const gate of cases) {
    for (const metric of cases) {
      const evidence = [];
      const manifests = {};
      function bind(id, state) {
        if (state === "plain") return null;
        if (state !== "missing") manifests[id] = manifest;
        const seen = state === "missing" ? "none" : "some 0";
        evidence.push(`⟨${state === "other" ? 1 : 0}, ${seen}, ${seen}⟩`);
        return state === "other" ? "sha256:" + "1".repeat(64) : ref;
      }
      const base = bootstrapAcceptanceTree({
        goal_id: "fixed", objective: "Measure latency",
        gates: [{id: "gate.test", title: "Verify", check_argv: command,
          sealed_holdout_ref: bind("gate.test", gate)}],
        metrics: [{id: "metric.time", metric: "time", unit: "ms", higher_is_better: false,
          measure_argv: command, sealed_holdout_ref: bind("metric.time", metric)}],
      });
      const tree = evaluateAcceptanceTree(base, {
        gate_results: [{gate_id: "gate.test", passed: true, candidate_ref: "A"}],
      });
      for (const gateIds of [undefined, []]) {
        let measured = false;
        try {
          const result = await runAcceptanceTreeLeaves({
            tree, workspaceRoot, candidateRef: "A", gateIds,
            metricIds: ["metric.time"], sealedHoldoutManifests: manifests,
          });
          measured = result.metric_readings.length === 1;
        } catch (error) {
          assert.match(error.message, /^(Missing|Invalid) sealed holdout/);
        }
        checks.push(`example : ready [${evidence.join(",")}] = ${measured} := by decide`);
      }
    }
  }

  for (const [idx, restore] of [true, false].entries()) {
    const mid = freezeOutOfTreeSealedHoldout({
      sealId: `mid-${idx}`, sourceRoot, relativePaths: ["sample"],
      sealDestinationRoot: join(root, "sealed"), solverWritableRoot: workspaceRoot,
    });
    extraSealedRoots.push(mid.sealed_root);
    const tamperCmd = [process.execPath, "-e",
      "const fs=require('node:fs'),[d,f,r]=process.argv.slice(1);fs.chmodSync(d,0o755);fs.chmodSync(f,0o644);" +
      "fs.writeFileSync(f,'tamper');if(r==='1'){fs.chmodSync(f,0o444);fs.chmodSync(d,0o555);}console.log(5);",
      mid.sealed_root, join(mid.sealed_root, "sample"), restore ? "1" : "0"];
    const midTree = evaluateAcceptanceTree(bootstrapAcceptanceTree({
      goal_id: `mid-${idx}`, objective: "Mid-run tamper",
      gates: [{id: "gate.test", title: "Verify", check_argv: command, sealed_holdout_ref: restore ? null : ref}],
      metrics: [{id: "metric.time", metric: "time", unit: "ms", higher_is_better: false,
        measure_argv: tamperCmd, sealed_holdout_ref: mid.seal_digest}],
    }), {gate_results: [{gate_id: "gate.test", passed: true, candidate_ref: "A"}]});
    let measured = false;
    try {
      const res = await runAcceptanceTreeLeaves({
        tree: midTree, workspaceRoot, candidateRef: "A", metricIds: ["metric.time"],
        sealedHoldoutManifests: {"gate.test": manifest, "metric.time": mid},
      });
      measured = res.metric_readings.length === 1;
    } catch (error) {
      assert.match(error.message, /^Sealed holdout changed during acceptance execution$/);
    }
    assert.equal(measured, false);
    const ev = restore ? "⟨0, some 0, none⟩" : "⟨0, some 0, some 0⟩, ⟨0, some 0, none⟩";
    checks.push(`example : ready [${ev}] = ${measured} := by decide`);
  }

  const sealDest = join(root, "sealed-v1"), roFile = join(sourceRoot, "ro_sample");
  const withSeal = async (sealId, rels, fn) => {
    const m = freezeOutOfTreeSeal({sealId, sourceRoot, relativePaths: rels, sealDestinationRoot: sealDest, solverWritableRoot: workspaceRoot});
    try { await fn(m); } finally { releaseOutOfTreeSeal(m.sealed_root); }
  };
  await writeFile(roFile, "readonly");
  await chmod(roFile, 0o444);
  for (const [id, rel, strat] of [["v1-copy", "sample", "isolated_copy"], ["v1-hard", "ro_sample", "hardlink"]]) {
    await withSeal(id, [rel], async m => {
      assert.equal(m.files[0].link_strategy, strat);
      const v = verifyOutOfTreeSeal(m, {solverWritableRoot: workspaceRoot});
      assert.equal(v.ok, true);
      checks.push(`example : sealValid ${auditDir(m, workspaceRoot)} = ${v.ok} := by decide`);
    });
  }
  assert.equal(lstatSync(roFile).mode & 0o777, 0o444);
  await chmod(roFile, 0o644);
  checks.push("example : freezeAdmitted false false = true := by decide");
  for (const [ov, esc, opts] of [[true, false, {sealDestinationRoot: workspaceRoot}], [false, true, {relativePaths: ["../escape"]}]]) {
    let ok = true;
    try { freezeOutOfTreeSeal({sealId: `rej-${ov}`, sourceRoot, relativePaths: ["sample"], sealDestinationRoot: sealDest, solverWritableRoot: workspaceRoot, ...opts}); }
    catch { ok = false; }
    assert.equal(ok, false);
    checks.push(`example : freezeAdmitted ${ov} ${esc} = ${ok} := by decide`);
  }

  const unlock = async (d, fn) => { await chmod(d, 0o755); await fn(); await chmod(d, 0o555); };
  const writeRo = async (p, s) => { await chmod(p, 0o644); await writeFile(p, s); await chmod(p, 0o444); };
  for (const [tag, want, mutate, pickSolver] of [
    ["intact", true, async () => {}],
    ["bytes", false, d => unlock(d, () => writeRo(join(d, "sample"), "XXXXX"))],
    ["mode", false, d => chmod(join(d, "sample"), 0o644)],
    ["extra-file", false, d => unlock(d, () => writeFile(join(d, "extra"), "x"))],
    ["extra-dir", false, d => unlock(d, async () => { await mkdir(join(d, "sub")); await chmod(join(d, "sub"), 0o555); })],
    ["symlink", false, d => unlock(d, () => symlink(join(sourceRoot, "sample"), join(d, "sym")))],
    ["manifest-data", false, (d, m) => writeRo(join(d, ".seal_manifest.json"), JSON.stringify({...m, seal_id: "forged"}))],
    ["manifest-mode", false, d => chmod(join(d, ".seal_manifest.json"), 0o644)],
    ["manifest-missing", false, d => unlock(d, () => rm(join(d, ".seal_manifest.json"), {force: true}))],
    ["dir-mode", false, d => chmod(d, 0o755)],
    ["overlap", false, async () => {}, d => d],
  ]) {
    await withSeal(`m-${tag}`, ["sample"], async m => {
      await mutate(m.sealed_root, m);
      const solver = pickSolver ? pickSolver(m.sealed_root) : workspaceRoot;
      const res = verifyOutOfTreeSeal(m, {solverWritableRoot: solver});
      assert.equal(res.ok, want, tag);
      checks.push(`example : sealValid ${auditDir(m, solver)} = ${res.ok} := by decide`);
    });
  }

  for (const tamper of [false, true]) {
    await withSeal(tamper ? "leaf-bad" : "leaf-ok", ["sample"], async m => {
      const pre = auditDir(m, workspaceRoot);
      let passed = false;
      try {
        const r = await runAdaptivePairedLeaf({
          strategy: "paired_abba", higherIsBetter: false, rounds: 2,
          measureBaseline: async () => 10,
          measureCandidate: async () => {
            if (tamper) await unlock(m.sealed_root, () => writeRo(join(m.sealed_root, "sample"), "mutated"));
            return 8;
          },
          sealedHoldout: {manifest: m, solverWritableRoot: workspaceRoot},
        });
        passed = r.seal_verified;
      } catch (err) {
        assert.match(err.message, /seal_verification_failed \(post\)/);
      }
      assert.equal(passed, !tamper);
      checks.push(`example : runAdmitted ${pre} ${auditDir(m, workspaceRoot)} = ${passed} := by decide`);
    });
  }
} finally {
  if (manifest) await chmod(manifest.sealed_root, 0o755);
  for (const d of extraSealedRoots) {
    try { await chmod(d, 0o755); await chmod(join(d, "sample"), 0o644); } catch {}
  }
  await rm(root, {recursive: true, force: true});
}
const model = await readFile(new URL("./HoldoutParity.lean", import.meta.url), "utf8");
execFileSync("lean", ["-DwarningAsError=true", "--stdin"], {
  input: [model, "open HoldoutParity", ...checks].join("\n"),
  stdio: ["pipe", "inherit", "inherit"], timeout: 60000,
});
for (const mutant of [
  "example : ready [⟨0, some 0, none⟩] = true := by decide",
  "example : sealValid ⟨true, true, true, true, true, 1, 0, 0, [⟨true, true, true, true⟩]⟩ = true := by decide",
  "example : sealValid ⟨true, true, true, true, true, 0, 0, 1, [⟨true, true, true, true⟩]⟩ = true := by decide",
  "example : freezeAdmitted true false = true := by decide",
]) {
  const res = spawnSync("lean", ["-DwarningAsError=true", "--stdin"], {
    input: [model, "open HoldoutParity", mutant].join("\n"), encoding: "utf8", timeout: 60000,
  });
  assert.equal(res.status, 1);
  assert.match(res.stdout + res.stderr, /is false/);
}
console.log(`Lean checked ${checks.length} holdout decisions and 4 negative controls`);
