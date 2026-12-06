import assert from "node:assert/strict";
import {existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import {fileURLToPath} from "node:url";

import {
  LEGACY_DASHBOARD_CANDIDATES,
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
