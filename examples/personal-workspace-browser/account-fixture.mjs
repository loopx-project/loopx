import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { testPythonScript } from "../../scripts/test-python.mjs";
import { withManagedFixture } from "./managed-fixture-process.mjs";

export function withAccountFixture(verify, {apiFallback = false} = {}) {
  const repoRoot = fileURLToPath(new URL("../../", import.meta.url));
  const plan = testPythonScript("examples/personal-workspace-browser/codex-account-clients-fixture.py",
    apiFallback ? ["--api-fallback"] : [], {repoRoot});
  return withManagedFixture(spawn(plan.command, plan.args, {cwd: repoRoot}), async ({next, control}) => {
    const {origin} = await next();
    return verify({origin, control});
  });
}
