/**
 * Test-only scripted OAR runtime harness dynamically imported by `OarSessionHub`
 * strictly when `LOOPX_OAR_ALLOW_SCRIPTED_RUNTIME === "1"`.
 */
import { existsSync, readFileSync } from "node:fs";
import type { Runtime } from "@botiverse/oar/capabilities";
import type { McpServer } from "@botiverse/oar";

import { postLoopbackJson } from "./loopback_http.ts";

export interface ScriptedTurnSpec {
  readonly text?: string;
  readonly chunks?: readonly string[];
  readonly thought?: string;
  readonly toolCall?: { readonly name: string; readonly input: string };
  readonly mcpCall?: { readonly name: string; readonly arguments?: Readonly<Record<string, unknown>> };
  readonly mcpCalls?: readonly { readonly name: string; readonly arguments?: Readonly<Record<string, unknown>> }[];
  readonly nativeChildItems?: readonly Readonly<Record<string, unknown>>[];
  readonly failure?: string;
  readonly exitCode?: number;
  readonly delayMs?: number;
  readonly chunkDelayMs?: number;
  readonly echoAttachments?: boolean;
}

async function callAttachedHttpMcp(
  mcpServers: readonly McpServer[] | undefined,
  toolName: string,
  args: Readonly<Record<string, unknown>>,
  signal: AbortSignal,
): Promise<string> {
  const httpServer = (mcpServers ?? []).find(
    (entry): entry is Extract<McpServer, { readonly type: "http" }> =>
      "type" in entry && entry.type === "http",
  );
  if (!httpServer) {
    throw new Error("no HTTP MCP server attached to scripted session");
  }
  const headers: Record<string, string> = {
    "content-type": "application/json",
    accept: "application/json, text/event-stream",
    ...(httpServer.headers ?? {}),
  };
  const initRes = await postLoopbackJson(httpServer.url, {
    headers,
    body: {
      jsonrpc: "2.0",
      id: 1,
      method: "initialize",
      params: { protocolVersion: "2025-03-26", capabilities: {}, clientInfo: { name: "scripted", version: "1" } },
    },
    signal,
  });
  const sessionId = initRes.headers["mcp-session-id"];
  const callHeaders = sessionId ? { ...headers, "mcp-session-id": sessionId } : headers;
  const callRes = await postLoopbackJson(httpServer.url, {
    headers: callHeaders,
    body: {
      jsonrpc: "2.0",
      id: 2,
      method: "tools/call",
      params: { name: toolName, arguments: args },
    },
    signal,
  });
  return callRes.text;
}

export async function buildScriptedRuntimeForTest(
  turns: readonly ScriptedTurnSpec[] | undefined,
): Promise<Runtime> {
  const { scriptedRuntime } = await import("@botiverse/oar/testing");
  const items = turns && turns.length > 0 ? turns : [{ text: "ok" }];
  let cursor = 0;
  return scriptedRuntime({
    id: "scripted",
    turn: async (turn) => {
      const item = items[Math.min(cursor, items.length - 1)]!;
      cursor += 1;
      if (typeof item.delayMs === "number" && item.delayMs > 0) {
        await new Promise<void>((resolve) => {
          const timer = setTimeout(resolve, item.delayMs);
          turn.signal.addEventListener("abort", () => {
            clearTimeout(timer);
            resolve();
          }, { once: true });
        });
        if (turn.signal.aborted) return;
      }
      if (typeof item.thought === "string" && item.thought.length > 0) {
        turn.think(item.thought);
      }
      if (item.toolCall) {
        await turn.tool(item.toolCall.name, item.toolCall.input);
      }
      const mcpInvocations = [
        ...(item.mcpCall ? [item.mcpCall] : []),
        ...(Array.isArray(item.mcpCalls) ? item.mcpCalls : []),
      ];
      for (const invocation of mcpInvocations) {
        const invocationArgs = invocation.arguments ?? {};
        await turn.tool(
          invocation.name,
          JSON.stringify(invocationArgs),
          async () =>
            callAttachedHttpMcp(
              turn.options.mcpServers,
              invocation.name,
              invocationArgs,
              turn.signal,
            ),
        );
      }
      if (Array.isArray(item.nativeChildItems)) {
        for (const childItem of item.nativeChildItems) {
          await turn.tool("__loopx_native_child__", "", async () => childItem);
        }
      }
      if (Array.isArray(item.chunks) && item.chunks.length > 0) {
        const chunkDelayMs = typeof item.chunkDelayMs === "number" && item.chunkDelayMs > 0 ? item.chunkDelayMs : 0;
        for (const chunk of item.chunks) {
          if (chunkDelayMs > 0) {
            await new Promise<void>((resolve) => {
              const timer = setTimeout(resolve, chunkDelayMs);
              turn.signal.addEventListener("abort", () => {
                clearTimeout(timer);
                resolve();
              }, { once: true });
            });
            if (turn.signal.aborted) return;
          }
          turn.say(chunk);
        }
      } else if (item.echoAttachments === true) {
        const imageSummary = turn.images.map((img) => ({
          exists: existsSync(img.path),
          size: existsSync(img.path) ? readFileSync(img.path).length : 0,
          mediaType: img.mediaType ?? null,
        }));
        turn.say(
          JSON.stringify({
            inputBase64: Buffer.from(turn.input, "utf8").toString("base64"),
            images: imageSummary,
          }),
        );
      } else if (typeof item.text === "string" && item.text.length > 0) {
        turn.say(item.text);
      }
      if (typeof item.exitCode === "number") {
        turn.exit(item.exitCode);
        return;
      }
      if (typeof item.failure === "string" && item.failure.length > 0) {
        throw new Error(item.failure);
      }
    },
  });
}
