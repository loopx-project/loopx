import { dirname, delimiter, join } from 'node:path';
import { startDaemon } from '../harness.mjs';

const [core, dataDir, registry, python, repository, workspace] = process.argv.slice(2);
for (const key of Object.keys(process.env)) {
  if (/^(LOOCHAT_|CALLI_|RAH_|LIMI_)/.test(key)) delete process.env[key];
}
process.env.PATH = dirname(python) + delimiter + process.env.PATH;
const daemon = await startDaemon({
  LOOPX_WORKBENCH_LOOPX_CORE_URL: core, LOOPX_WORKBENCH_LOOPX_REGISTRY: registry,
  LOOPX_WORKBENCH_LOOPX_CMD: 'python -m loopx.cli', LOOPX_WORKBENCH_LOOPX_CWD: repository,
  LOOPX_WORKBENCH_DATA_DIR: dataDir, LOOPX_WORKBENCH_WORKDIRS: workspace,
  LOOPX_WORKBENCH_ENV_FILE: join(dataDir, 'no-env-file'),
  LOOPX_WORKBENCH_AGENTS_JSON: JSON.stringify({ agents: [{ id: 'claude', adapter: 'claude', command: ['fake-claude'] }] }),
});
try {
  console.log(JSON.stringify({ base: daemon.base, token: daemon.token }));
  // The Python fixture closes stdin after its assertions, including on failure.
  for await (const chunk of process.stdin) break;
} finally {
  await daemon.stop();
}
