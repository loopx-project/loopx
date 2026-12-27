import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { isAbsolute, relative, resolve, sep } from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

// In development the UI runs on Vite and forwards /api to the daemon.
// Override the target with LOOPX_WORKBENCH_DAEMON_URL when the daemon is not on localhost:8787.
const daemon = process.env.LOOPX_WORKBENCH_DAEMON_URL ?? process.env.LOOCHAT_DAEMON_URL ?? 'http://127.0.0.1:8787';
const appDir = resolve(import.meta.dirname, '../..');
const repoDir = resolve(appDir, '../..');

// A release can reuse the UI and daemon only if all repository modules bundled outside apps/workbench still match.
function recordSharedBuildInputs(): Plugin {
  const app = appDir;
  const repo = repoDir;
  return {
    name: 'workbench-release-inputs',
    apply: 'build',
    writeBundle() {
      const files = new Set<string>();
      for (const id of this.getModuleIds()) {
        const file = id.split('?', 1)[0];
        if (!isAbsolute(file) || !relative(app, file).startsWith('..' + sep)) continue;
        const path = relative(repo, file);
        if (path.startsWith('..' + sep) || isAbsolute(path)) {
          this.error('Workbench release input is outside the source repository.');
        }
        files.add(path.split(sep).join('/'));
      }
      const webOnlyList = [...files].sort();
      writeFileSync(resolve(app, 'node_modules/.loopx-web-only-inputs.json'), JSON.stringify(webOnlyList));
      const daemonManifest = resolve(app, 'node_modules/.loopx-daemon-inputs.json');
      if (existsSync(daemonManifest)) {
        for (const item of JSON.parse(readFileSync(daemonManifest, 'utf8')) as string[]) {
          files.add(item);
        }
      }
      writeFileSync(resolve(app, 'node_modules/.loopx-web-inputs.json'), JSON.stringify([...files].sort()));
    },
  };
}

export default defineConfig({
  plugins: [react(), ...(process.env.LOOPX_WORKBENCH_RELEASE_BUILD === '1' ? [recordSharedBuildInputs()] : [])],
  resolve: {
    alias: [
      { find: /^@loopx\/lark$/, replacement: resolve(repoDir, 'packages/loopx-lark/src/index.ts') },
      { find: /^@loopx\/lark\/(.+)$/, replacement: resolve(repoDir, 'packages/loopx-lark/src/$1') },
    ],
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      // ws: the desktop's VNC stream is the one WebSocket.
      '/api': { target: daemon, changeOrigin: false, ws: true },
    },
  },
  // noVNC uses top-level await: the oldest browsers that have it (Safari 15, 2021).
  optimizeDeps: { esbuildOptions: { target: 'es2022' } },
  build: {
    target: ['chrome89', 'edge89', 'firefox89', 'safari15'],
    outDir: 'dist',
    // Keep the published UI available if a build fails or is interrupted.
    emptyOutDir: false,
    sourcemap: false,
  },
});
