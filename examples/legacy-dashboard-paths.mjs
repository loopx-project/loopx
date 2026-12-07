import { existsSync } from "node:fs";
import { resolve } from "node:path";

export const LEGACY_DASHBOARD_CANDIDATES = [
  "deprecated/dashboard",
  "apps/presentation/dashboard",
];

export function legacyDashboardRelpath(repoRoot) {
  for (const candidate of LEGACY_DASHBOARD_CANDIDATES) {
    if (existsSync(resolve(repoRoot, candidate, "package.json"))) return candidate;
  }
  for (const candidate of LEGACY_DASHBOARD_CANDIDATES) {
    if (existsSync(resolve(repoRoot, candidate))) return candidate;
  }
  return LEGACY_DASHBOARD_CANDIDATES[LEGACY_DASHBOARD_CANDIDATES.length - 1];
}

export function legacyDashboardDir(repoRoot) {
  return resolve(repoRoot, legacyDashboardRelpath(repoRoot));
}

export function legacyDashboardPath(repoRoot, ...parts) {
  return resolve(legacyDashboardDir(repoRoot), ...parts);
}
