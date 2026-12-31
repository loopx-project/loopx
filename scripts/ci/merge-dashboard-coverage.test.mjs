import assert from "node:assert/strict";
import {test} from "node:test";
import {mkdtemp, mkdir, writeFile, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {resolve} from "node:path";
import {writeDashboardBrowserCoverage} from "../../examples/dashboard-browser-coverage.mjs";
import {scenarioCatalog} from "../../examples/personal-workspace-browser-smoke.mjs";
import {spawnSync} from "node:child_process";
test("coverage merge preserves disjoint hits and rejects missing or duplicate acceptance", async () => {
  const root = await mkdtemp(resolve(tmpdir(), "loopx-dashboard-coverage-"));
  const source = "apps/presentation/dashboard/src/example.ts";
  const file = hit => ({path:source, statementMap:{0:{start:{line:1,column:0},end:{line:1,column:1}}},fnMap:{},branchMap:{},s:{0:hit},f:{},b:{}});
  const receipts = [1, 2, 3].map(index => {
    const partition = scenarioCatalog.filter((_, offset) => offset % 3 === index - 1);
    return {
      shard: `${index}/3`,
      catalog_count: scenarioCatalog.length,
      selected: partition.map(scenario => scenario.id),
      scenarios: Object.fromEntries(partition.map(({id, requiresBackendReadback}) => [
        id, {status: "PASS", ...(requiresBackendReadback ? {backend_readback_verified: true} : {})},
      ])),
    };
  });
  const writeReceipt = async (index, row) => writeFile(
    resolve(root, `dashboard-coverage-${index}/acceptance-results.json`), JSON.stringify(row));
  const run = () => spawnSync(process.execPath, [resolve("scripts/ci/merge-dashboard-coverage.mjs"),root,resolve(root,"merged")],{encoding:"utf8"});
  try {
    for (let index=1;index<=3;index+=1) {
      const shard = resolve(root,`dashboard-coverage-${index}`);
      await mkdir(shard);
      await writeReceipt(index, receipts[index - 1]);
      await writeFile(resolve(shard,"browser-coverage.json"),JSON.stringify({[source]:file(index===2?1:0)}));
      if (index === 1) await writeFile(resolve(shard,"lcov.info"),"unit-coverage-preserved");
    }
    const result = run();
    assert.equal(result.status,0,result.stderr);
    assert.match(await readFile(resolve(root,"merged/browser-lcov.info"),"utf8"),/DA:1,1/);
    assert.equal(await readFile(resolve(root,"merged/lcov.info"),"utf8"),"unit-coverage-preserved");
    await rm(resolve(root,"dashboard-coverage-1/lcov.info"));
    assert.notEqual(run().status,0,"unit coverage is still required");
    await writeFile(resolve(root,"dashboard-coverage-1/lcov.info"),"unit-coverage-preserved");
    const required = scenarioCatalog.find(scenario => scenario.requiresBackendReadback).id;
    const index = receipts.findIndex(row => row.selected.includes(required)) + 1;
    for (const [reason, change] of [
      ["unknown replacement", row => {
        row.selected[row.selected.indexOf(required)] = "unknown";
        row.scenarios.unknown = row.scenarios[required];
        delete row.scenarios[required];
      }],
      ["overlapping shards", row => row.selected.push(receipts[index % 3].selected[0])],
      ["extra failure", row => {row.scenarios.extra = {status: "FAIL"};}],
      ["failed scenario", row => {row.scenarios[required].status = "FAIL";}],
      ["missing readback", row => {delete row.scenarios[required].backend_readback_verified;}],
    ]) {
      const changed = structuredClone(receipts[index - 1]);
      change(changed);
      await writeReceipt(index, changed);
      const rejected = run();
      assert.equal(rejected.status, 1, reason);
      if (reason === "missing readback") assert.match(rejected.stderr, /Required backend readback/);
    }
    await writeReceipt(index, receipts[index - 1]);
    await rm(resolve(root,"dashboard-coverage-3"),{recursive:true});
    assert.notEqual(run().status,0);
  } finally { await rm(root,{recursive:true,force:true}); }
});

test("only source entries contribute to a fresh Dashboard coverage report", async () => {
  const root = await mkdtemp(resolve(tmpdir(), "loopx-browser-coverage-"));
  try {
    const outputDir = resolve(root,"coverage/dashboard");
    const options = {repoRoot:root,dashboardDir:resolve(root,"apps/presentation/dashboard"),outputDir};
    const source = {url:"http://localhost/src/example.ts",source:"const a = 1;\n",functions:[{functionName:"",isBlockCoverage:true,ranges:[{startOffset:0,endOffset:13,count:1}]}]};
    const compiled = {...source, url:"http://localhost/chat/assets/example.js"};
    await assert.rejects(writeDashboardBrowserCoverage([compiled], options), /no mapped dashboard coverage/);
    await writeDashboardBrowserCoverage([compiled, source, compiled], options);
    const coverage = JSON.parse(await readFile(resolve(outputDir,"browser-coverage.json"),"utf8"));
    assert.deepEqual(Object.keys(coverage), ["apps/presentation/dashboard/src/example.ts"]);
    assert.match(await readFile(resolve(outputDir,"browser-lcov.info"),"utf8"),/DA:1,1/);
  } finally { await rm(root,{recursive:true,force:true}); }
});
