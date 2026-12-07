import { pathToFileURL } from "node:url";
import { legacyDashboardPath } from "../legacy-dashboard-paths.mjs";
import { installApi, outputDir, repoRoot } from "./fixture.mjs";

const { verifyWorkspaceLocales } = await import(
  pathToFileURL(legacyDashboardPath(repoRoot, "smoke/workspace-locale-browser-smoke.mjs")).href
);

export const workspaceLocaleScenario = {
  id: "workspace-locale",
  async run({ browser, url }) {
    await verifyWorkspaceLocales({ browser, url, installApi, outputDir });
    return { coverageEntries: [], note: "First-use browser language, saved choice, storage fallback, Settings, and mobile layout passed" };
  },
};
