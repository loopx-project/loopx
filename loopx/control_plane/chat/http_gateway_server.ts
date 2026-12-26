/**
 * Standalone Node 24 CLI daemon entrypoint for the opt-in LoopX Chat TS HTTP/SSE Gateway.
 *
 * Usage:
 *   node --experimental-strip-types loopx/control_plane/chat/http_gateway_server.ts \
 *     --host 127.0.0.1 --port 0 --upstream http://127.0.0.1:18980 \
 *     --python-version 3.12 [--usage-state-path <file>] \
 *     [--runtime-root <dir> [--native-oar-runtime]]
 */

import path from "node:path";
import type { AddressInfo } from "node:net";
import { OarSessionHub } from "../oar/session_hub.ts";
import { TsChatOarRuntime } from "./chat_oar_runtime.ts";
import {
  createChatHttpGateway,
  isLoopbackHost,
  validateUpstreamUrl,
} from "./http_gateway.ts";

const PYTHON_VERSION_RE = /^3\.\d{1,2}$/;

interface CliArgs {
  host: string;
  port: number;
  upstream: string;
  usageStatePath?: string;
  pythonVersion: string;
  version?: string;
  installChannel?: string;
  runtimeRoot?: string;
  nativeOarRuntime: boolean;
}

function parseArgs(argv: readonly string[]): CliArgs {
  let host = "127.0.0.1";
  let port = 0;
  let upstream = "";
  let usageStatePath: string | undefined;
  let pythonVersion = "";
  let version: string | undefined;
  let installChannel: string | undefined;
  let runtimeRoot: string | undefined;
  let nativeOarRuntime = false;

  const requireValue = (flag: string, index: number): string => {
    const value = argv[index];
    if (value === undefined || value.startsWith("--")) {
      throw new Error(`missing value for ${flag}`);
    }
    return value;
  };

  for (let i = 0; i < argv.length; i += 1) {
    const flag = argv[i];
    if (flag === "--host") {
      host = requireValue(flag, ++i);
    } else if (flag === "--port") {
      const raw = requireValue(flag, ++i);
      if (!/^\d+$/.test(raw)) throw new Error("--port must be an integer between 0 and 65535");
      port = Number(raw);
      if (!Number.isInteger(port) || port < 0 || port > 65_535) {
        throw new Error("--port must be an integer between 0 and 65535");
      }
    } else if (flag === "--upstream") {
      upstream = requireValue(flag, ++i);
    } else if (flag === "--usage-state-path") {
      usageStatePath = path.resolve(requireValue(flag, ++i));
    } else if (flag === "--python-version") {
      pythonVersion = requireValue(flag, ++i);
    } else if (flag === "--version") {
      version = requireValue(flag, ++i);
    } else if (flag === "--install-channel") {
      installChannel = requireValue(flag, ++i);
    } else if (flag === "--runtime-root") {
      runtimeRoot = path.resolve(requireValue(flag, ++i));
    } else if (flag === "--native-oar-runtime") {
      nativeOarRuntime = true;
    } else {
      throw new Error(`unknown flag: ${flag}`);
    }
  }

  if (!isLoopbackHost(host)) {
    throw new Error("Chat gateway requires a loopback --host (127.0.0.1, ::1, or localhost)");
  }
  if (!upstream) {
    throw new Error("--upstream is required");
  }
  validateUpstreamUrl(upstream);
  if (!PYTHON_VERSION_RE.test(pythonVersion)) {
    throw new Error("--python-version is required and must match 3.x (e.g. 3.12)");
  }
  if (nativeOarRuntime && !runtimeRoot) {
    throw new Error("--native-oar-runtime requires --runtime-root");
  }

  return {
    host,
    port,
    upstream,
    pythonVersion,
    nativeOarRuntime,
    ...(usageStatePath !== undefined ? { usageStatePath } : {}),
    ...(version !== undefined ? { version } : {}),
    ...(installChannel !== undefined ? { installChannel } : {}),
    ...(runtimeRoot !== undefined ? { runtimeRoot } : {}),
  };
}

function formatListenUrl(host: string, port: number): string {
  const normalized = host.trim().toLowerCase();
  const urlHost = normalized === "::1" || normalized === "[::1]" ? "[::1]" : normalized;
  return `http://${urlHost}:${port}`;
}

async function main(): Promise<void> {
  const args = parseArgs(process.argv.slice(2));
  const bindHost = args.host.trim().replace(/^\[|\]$/g, "");
  const oarRuntime =
    args.nativeOarRuntime && args.runtimeRoot
      ? new TsChatOarRuntime({
          runtimeRoot: args.runtimeRoot,
          hub: new OarSessionHub(),
        })
      : undefined;
  const gateway = createChatHttpGateway({
    upstreamUrl: args.upstream,
    usageStatePath: args.usageStatePath,
    pythonVersion: args.pythonVersion,
    version: args.version,
    installChannel: args.installChannel,
    runtimeRoot: args.runtimeRoot,
    oarRuntime,
    ownsOarRuntime: oarRuntime !== undefined,
  });

  if (gateway.startupRecovery) {
    await gateway.startupRecovery;
  }

  await new Promise<void>((resolve, reject) => {
    gateway.server.once("error", reject);
    gateway.server.listen({ host: bindHost, port: args.port }, () => {
      gateway.server.off("error", reject);
      resolve();
    });
  });

  const address = gateway.server.address() as AddressInfo;
  const ready = {
    schema_version: "loopx_chat_http_gateway_ready_v0",
    url: formatListenUrl(args.host, address.port),
    port: address.port,
    host: args.host,
    native_routes: [...gateway.nativeRoutes],
    upstream: gateway.upstreamUrl.origin,
  };
  process.stdout.write(`${JSON.stringify(ready)}\n`);

  let shuttingDown = false;
  const shutdown = () => {
    if (shuttingDown) return;
    shuttingDown = true;
    const forceTimer = setTimeout(() => {
      gateway.server.closeAllConnections?.();
      process.exit(0);
    }, 3_000);
    forceTimer.unref();
    void gateway
      .close()
      .catch(() => {})
      .finally(() => {
        clearTimeout(forceTimer);
        process.exit(0);
      });
  };

  process.once("SIGINT", shutdown);
  process.once("SIGTERM", shutdown);
}

main().catch((error: unknown) => {
  const message = error instanceof Error ? error.message : String(error);
  process.stderr.write(`${JSON.stringify({ ok: false, error: message })}\n`);
  process.exitCode = 1;
});
