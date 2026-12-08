import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, type ProxyOptions } from "vite";
import { createRepoRootVitePlugin } from "./repo-root-anchor.mjs";

const statusTarget = "http://127.0.0.1:8766";
const statusProxy: ProxyOptions = {
  target: statusTarget,
  changeOrigin: false,
};
const chatTarget = "http://127.0.0.1:8767";
const chatProxy: ProxyOptions = {
  target: chatTarget,
  changeOrigin: true,
  configure(proxy) {
    proxy.on("proxyReq", (proxyRequest, request) => {
      // Only the dashboard's own browser requests may cross the dev proxy.
      const dashboardHost = `127.0.0.1:${request.socket.localPort}`;
      if (request.headers.host === dashboardHost && request.headers.origin === `http://${dashboardHost}`) {
        proxyRequest.setHeader("Origin", chatTarget);
      }
    });
  },
};

export default defineConfig({
  plugins: [createRepoRootVitePlugin(import.meta.dirname), react(), tailwindcss()],
  worker: {
    plugins: () => [createRepoRootVitePlugin(import.meta.dirname)],
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/periodic-report-workspace": statusProxy,
      "/periodic-report-workspace-projection": statusProxy,
      "/extension-presentation-surfaces": statusProxy,
      "/extension-projection": statusProxy,
      "/status.json": statusProxy,
      "/ssh-hosts": chatProxy,
      "/api/chat": chatProxy,
      "/api/actions": chatProxy,
      "/api/goals": chatProxy,
      "/api/ssh-source": chatProxy,
    },
  },
  preview: {
    host: "127.0.0.1",
    port: 4173,
  },
});
