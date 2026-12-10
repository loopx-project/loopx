import assert from "node:assert/strict";
import {existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {fileURLToPath, pathToFileURL} from "node:url";

import {
  LEGACY_DASHBOARD_CANDIDATES,
  importLegacyDashboardModule,
  legacyDashboardPath,
  legacyDashboardRelpath,
} from "./legacy_dashboard_paths.ts";

const repoRoot = fileURLToPath(new URL("../../", import.meta.url));

test("legacyDashboardRelpath prefers deprecated/dashboard when both manifests exist", t => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-legacy-dashboard-paths-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));

  for (const rel of LEGACY_DASHBOARD_CANDIDATES) {
    mkdirSync(join(dir, rel), {recursive: true});
    writeFileSync(join(dir, rel, "package.json"), '{"name":"loopx-dashboard"}\n', "utf8");
  }

  assert.equal(legacyDashboardRelpath(dir), "deprecated/dashboard");
  assert.equal(legacyDashboardPath(dir, "package.json"), join(dir, "deprecated/dashboard", "package.json"));
});

test("legacyDashboardRelpath falls back to apps/presentation/dashboard before relocation", t => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-legacy-dashboard-paths-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));

  mkdirSync(join(dir, "apps/presentation/dashboard"), {recursive: true});
  writeFileSync(join(dir, "apps/presentation/dashboard/package.json"), '{"name":"loopx-dashboard"}\n', "utf8");

  assert.equal(legacyDashboardRelpath(dir), "apps/presentation/dashboard");
});

test("legacyDashboardPath locates package.json in the active checkout", () => {
  assert.equal(existsSync(legacyDashboardPath(repoRoot, "package.json")), true);
});

test("importLegacyDashboardModule re-anchors relocated depth-3 loopx imports to the shared repo module", async t => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-legacy-dashboard-import-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));

  const sharedDir = join(dir, "loopx/control_plane");
  const featureDir = join(dir, "deprecated/dashboard/src/features/personal-workspace");
  mkdirSync(sharedDir, {recursive: true});
  mkdirSync(featureDir, {recursive: true});
  writeFileSync(join(dir, "deprecated/dashboard/package.json"), '{"name":"loopx-dashboard","type":"module"}\n', "utf8");
  writeFileSync(
    join(sharedDir, "runtime_timestamp.ts"),
    'export const sharedIdentity = {source: "shared"};\nexport function parseMarker(value: string): string { return value.trim(); }\n',
    "utf8",
  );
  // 6 parent hops assume apps/presentation/dashboard (depth 3); under deprecated/dashboard
  // (depth 2) they overshoot the temp repo root unless re-anchored to `dir`.
  writeFileSync(
    join(featureDir, "research-record-search.ts"),
    'import {parseMarker, sharedIdentity} from "../../../../../../loopx/control_plane/runtime_timestamp.ts";\n'
      + 'export {sharedIdentity};\n'
      + 'export function normalize(value: string): string { return parseMarker(value); }\n',
    "utf8",
  );

  const direct = await import(pathToFileURL(join(sharedDir, "runtime_timestamp.ts")).href) as {
    sharedIdentity: {source: string};
  };
  const relocated = await importLegacyDashboardModule<{
    sharedIdentity: {source: string};
    normalize: (value: string) => string;
  }>(dir, "src/features/personal-workspace/research-record-search.ts");

  assert.equal(relocated.normalize("  2026-03-03Z  "), "2026-03-03Z");
  assert.equal(relocated.sharedIdentity, direct.sharedIdentity, "Relocated import must load the exact same shared module instance");
});
