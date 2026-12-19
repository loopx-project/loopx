// The daemon compiler and Vite write separate dist trees. Keep existing installs
// sequential so a daemon failure cannot replace a previously published UI.
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';

const parallel = process.platform === 'darwin'
  && process.env.LOOPX_WORKBENCH_RELEASE_BUILD === '1'
  && !existsSync('packages/daemon/dist') && !existsSync('packages/web/dist');

function build(workspace) {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [process.env.npm_execpath, 'run', 'build', '-w', workspace], {
      stdio: 'inherit',
    });
    child.once('error', (error) => { console.error(error.message); resolve(1); });
    child.once('close', (code) => resolve(code ?? 1));
  });
}

const daemon = build('@loopx/workbench-daemon');
if (parallel) {
  // Join both writers before the installer can prune or discard staging.
  const [server, web] = await Promise.all([daemon, build('@loopx/workbench-web')]);
  process.exitCode = server || web;
} else {
  process.exitCode = (await daemon) || await build('@loopx/workbench-web');
}
