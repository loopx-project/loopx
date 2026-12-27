import {readFile, mkdir, copyFile} from "node:fs/promises";
import {createRequire} from "node:module";
import {resolve} from "node:path";
import assert from "node:assert/strict";
import {scenarioCatalog, requireBackendReadback} from "../../examples/personal-workspace-browser-smoke.mjs";
import {selectScenarioShard} from "../../examples/personal-workspace-browser/shard.mjs";

const require = createRequire(import.meta.url);
const {createCoverageMap} = require("istanbul-lib-coverage");
const {createContext} = require("istanbul-lib-report");
const reports = require("istanbul-reports");
const [input, output] = process.argv.slice(2);
if (!input || !output) throw new Error("Expected input and output coverage directories");
const coverage = createCoverageMap({});
const catalogIds = scenarioCatalog.map(scenario => scenario.id);
assert.equal(new Set(catalogIds).size, catalogIds.length, "Duplicate Dashboard scenario");
for (let index = 1; index <= 3; index += 1) {
  const shard = resolve(input, `dashboard-coverage-${index}`);
  const result = JSON.parse(await readFile(resolve(shard, "acceptance-results.json"), "utf8"));
  const key = `${index}/3`;
  const partition = selectScenarioShard(scenarioCatalog, key);
  const expected = partition.map(scenario => scenario.id);
  assert.equal(result.shard, key);
  assert.equal(result.catalog_count, catalogIds.length);
  assert.deepEqual(result.selected, expected, `Unexpected Dashboard selection for ${key}`);
  assert.deepEqual(Object.keys(result.scenarios).sort(), [...expected].sort());
  for (const scenario of partition) {
    const row = result.scenarios[scenario.id];
    assert.equal(row.status, "PASS", scenario.id);
    requireBackendReadback(scenario, {backendReadbackVerified: row.backend_readback_verified});
  }
  coverage.merge(JSON.parse(await readFile(resolve(shard, "browser-coverage.json"), "utf8")));
}
if (coverage.files().length === 0) throw new Error("No Dashboard browser coverage");
await mkdir(output, {recursive:true});
await copyFile(resolve(input, "dashboard-coverage-1/lcov.info"), resolve(output, "lcov.info"));
reports.create("lcovonly", {file:"browser-lcov.info"}).execute(createContext({dir:output, coverageMap:coverage}));
console.log(`Merged ${catalogIds.length} accepted Dashboard scenarios`);
