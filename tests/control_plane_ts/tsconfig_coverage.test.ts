import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import test from "node:test";

const REPO_ROOT = resolve(import.meta.dirname, "../..");
const TSCONFIG_PATH = resolve(REPO_ROOT, "tsconfig.control-plane.json");
const LEGACY_TEST_EXCLUDE_CEILING = 53;

interface ControlPlaneTsConfig {
  include?: string[];
  exclude?: string[];
}

function loadTsConfig(): ControlPlaneTsConfig {
  return JSON.parse(readFileSync(TSCONFIG_PATH, "utf8")) as ControlPlaneTsConfig;
}

test("tsconfig.control-plane.json includes all control_plane_ts tests and shipped TS modules by default", () => {
  const config = loadTsConfig();
  const include = config.include ?? [];
  assert.ok(
    include.includes("loopx/control_plane/**/*.ts"),
    "control_plane sources must stay included",
  );
  assert.ok(
    include.includes("loopx/capabilities/manager_context/discovery_projection.ts"),
    "shipped runtime-loaded TS capability module must stay typechecked",
  );
  assert.ok(
    include.includes("tests/control_plane_ts/**/*.ts"),
    "all control_plane_ts tests must be typechecked by default instead of an opt-in allowlist",
  );
});

test("tsconfig.control-plane.json legacy test exclude list is sorted, real, and strictly bounded", () => {
  const config = loadTsConfig();
  const exclude = config.exclude ?? [];
  assert.ok(
    exclude.length <= LEGACY_TEST_EXCLUDE_CEILING,
    `legacy exclude list grew past ceiling (${exclude.length} > ${LEGACY_TEST_EXCLUDE_CEILING}); fix TS errors instead of excluding new test files`,
  );
  assert.deepEqual(
    exclude,
    [...exclude].sort(),
    "exclude entries must stay sorted for clean review diffs",
  );
  assert.equal(
    new Set(exclude).size,
    exclude.length,
    "exclude entries must not contain duplicates",
  );
  for (const entry of exclude) {
    assert.ok(
      entry.startsWith("tests/control_plane_ts/") && entry.endsWith(".ts"),
      `only legacy test files may appear in exclude: ${entry}`,
    );
    assert.ok(
      existsSync(resolve(REPO_ROOT, entry)),
      `remove retired or renamed test from tsconfig exclude: ${entry}`,
    );
  }
});
