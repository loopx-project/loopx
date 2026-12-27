// Each test worker and its fake agents use an isolated home, never the developer's home.
import { mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
// macOS supplies a long, symlinked TMPDIR. Child processes canonicalize cwd,
// and a fixture's socket can exceed sockaddr_un before the agent even starts.
if (process.platform === 'darwin') process.env.TMPDIR = realpathSync('/tmp');
const testHome = mkdtempSync(join(tmpdir(), 'loopx-workbench-test-home-'));
process.env.HOME = testHome;
// Tests may run inside an agent session; never let its gateway or credentials reach the fakes.
for (const name of Object.keys(process.env)) {
  if (/^(ANTHROPIC_|CLAUDE_CODE_|CLAUDE_CONFIG_DIR$|LOOPX_WORKBENCH_AGY_HOME$|LOOCHAT_AGY_HOME$|XDG_CONFIG_HOME$|GH_CONFIG_DIR$|GIT_CONFIG_GLOBAL$)/.test(name)) delete process.env[name];
}
process.on('exit', () => rmSync(testHome, { recursive: true, force: true }));
