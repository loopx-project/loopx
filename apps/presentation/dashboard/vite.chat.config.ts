import { readFileSync } from "node:fs";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { resolve } from "node:path";
import { defineConfig, type Plugin } from "vite";
import {
  createRepoRootVitePlugin,
  findLoopxRepoRoot,
} from "./repo-root-anchor.mjs";

const dashboardDir = import.meta.dirname;
const repoRoot = findLoopxRepoRoot(dashboardDir);
const dashboardPublicDir = resolve(dashboardDir, "public");
const chatOutDir =
  process.env.LOOPX_CHAT_OUT_DIR ?? resolve(repoRoot, "loopx/web/chat");
const sharedPwaAssets = ["favicon.svg", "manifest.webmanifest", "pwa/icon-192.png", "pwa/icon-512.png"] as const;

function emitSharedPwaAssets(): Plugin {
  return {
    name: "loopx-shared-dashboard-pwa-assets",
    generateBundle() {
      for (const relativePath of sharedPwaAssets) {
        this.emitFile({
          type: "asset",
          fileName: relativePath,
          source: readFileSync(resolve(dashboardPublicDir, relativePath)),
        });
      }
    },
  };
}

export default defineConfig({
  root: resolve(dashboardDir, "chat"),
  base: "/chat/",
  // The chat bundle shares the root dashboard's manifest and icons without
  // copying unrelated showcase assets into the packaged chat directory.
  publicDir: false,
  plugins: [
    createRepoRootVitePlugin(dashboardDir),
    react(),
    tailwindcss(),
    emitSharedPwaAssets(),
  ],
  worker: {
    plugins: () => [createRepoRootVitePlugin(dashboardDir)],
  },
  build: {
    outDir: chatOutDir,
    // The delivery builder stages output and retains only an explicit prior delivery.
    emptyOutDir: true,
  },
});
