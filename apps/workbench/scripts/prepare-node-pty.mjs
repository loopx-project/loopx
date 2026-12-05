import { chmodSync, statSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';

if (process.platform === 'darwin') {
  const requireFromDaemon = createRequire(new URL('../packages/daemon/package.json', import.meta.url));
  const moduleDir = dirname(requireFromDaemon.resolve('node-pty/package.json'));
  const helper = join(moduleDir, 'prebuilds', `darwin-${process.arch}`, 'spawn-helper');
  const mode = statSync(helper, { throwIfNoEntry: false })?.mode;

  // node-pty 1.1.0 ships the Darwin prebuild helper without execute bits.
  // A source build has its own executable helper under build/Release.
  if (mode !== undefined && (mode & 0o111) !== 0o111) {
    chmodSync(helper, (mode & 0o777) | 0o111);
  }
}
