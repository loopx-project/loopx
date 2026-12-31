// Each test worker and its fake agents use an isolated home, never the developer's home.
import { mkdtempSync, realpathSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
// macOS supplies a long, symlinked TMPDIR. Child processes canonicalize cwd,
// and a fixture's socket can exceed sockaddr_un before the agent even starts.
if (process.platform === 'darwin') process.env.TMPDIR = realpathSync('/tmp');
const testHome = mkdtempSync(join(tmpdir(), 'loopx-workbench-test-home-'));
process.env.HOME = testHome;
// A null ledger endpoint does not disable the HTTP adapter's default Core.
// Keep unconfigured reads off the operator's live service. Integration tests
// supply their own endpoint when they need a successful Core response.
const offline = createServer((_req, res) => {
  res.writeHead(503, { 'Content-Type': 'application/json', Connection: 'close' });
  res.end('{"error":"loopx_core_unavailable"}');
});
await new Promise((resolve, reject) => {
  offline.once('error', reject);
  offline.listen(0, '127.0.0.1', resolve);
});
offline.unref();
process.env.LOOPX_WORKBENCH_LOOPX_CORE_URL = `http://127.0.0.1:${offline.address().port}`;
delete process.env.LOOCHAT_LOOPX_CORE_URL;
// Tests may run inside an agent session; never let its gateway or credentials reach the fakes.
for (const name of Object.keys(process.env)) {
  if (/^(ANTHROPIC_|CLAUDE_CODE_|CLAUDE_CONFIG_DIR$|LOOPX_WORKBENCH_AGY_HOME$|LOOCHAT_AGY_HOME$|XDG_CONFIG_HOME$|GH_CONFIG_DIR$|GIT_CONFIG_GLOBAL$)/.test(name)) delete process.env[name];
}
process.on('exit', () => rmSync(testHome, { recursive: true, force: true }));
