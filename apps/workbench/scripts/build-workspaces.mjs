// The daemon compiler and Vite write separate dist trees. Keep existing installs
// sequential so a daemon failure cannot replace a previously published UI.
import { spawn } from 'node:child_process';
import { existsSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { resolve } from 'node:path';

const releaseBuild = process.env.LOOPX_WORKBENCH_RELEASE_BUILD === '1';
const parallel = process.platform === 'darwin'
  && releaseBuild
  && !existsSync('packages/daemon/dist') && !existsSync('packages/web/dist');

function build(workspace) {
  return new Promise((resolveCode) => {
    const child = spawn(process.execPath, [process.env.npm_execpath, 'run', 'build', '-w', workspace], {
      stdio: 'inherit',
    });
    child.once('error', (error) => { console.error(error.message); resolveCode(1); });
    child.once('close', (code) => resolveCode(code ?? 1));
  });
}

function finalizeSharedBuildInputs(ok) {
  if (!releaseBuild || !existsSync('node_modules')) return;
  const daemonFile = resolve('node_modules/.loopx-daemon-inputs.json');
  const webOnlyFile = resolve('node_modules/.loopx-web-only-inputs.json');
  const mergedFile = resolve('node_modules/.loopx-web-inputs.json');
  try {
    if (!ok) return;
    const sources = [daemonFile, webOnlyFile, mergedFile].filter((file) => existsSync(file));
    if (sources.length === 0) return;
    const merged = new Set();
    for (const file of sources) {
      for (const entry of JSON.parse(readFileSync(file, 'utf8'))) {
        if (typeof entry === 'string') merged.add(entry);
      }
    }
    writeFileSync(mergedFile, JSON.stringify([...merged].sort()));
  } finally {
    rmSync(daemonFile, { force: true });
    rmSync(webOnlyFile, { force: true });
  }
}

const daemon = build('@loopx/workbench-daemon');
if (parallel) {
  // Join both writers before the installer can prune or discard staging.
  const [server, web] = await Promise.all([daemon, build('@loopx/workbench-web')]);
  process.exitCode = server || web;
} else {
  process.exitCode = (await daemon) || await build('@loopx/workbench-web');
}
finalizeSharedBuildInputs(process.exitCode === 0);
