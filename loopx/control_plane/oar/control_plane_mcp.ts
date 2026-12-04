/**
 * In-process LoopX Control Plane MCP server backed by OAR's `serveMcpTools`.
 *
 * Exposes session/turn-scoped control-plane tools directly over loopback HTTP
 * MCP (authenticated by OAR) and calls LoopX's TypeScript authority stores
 * directly in-process — eliminating per-tool CLI forks, custom AF_UNIX sockets
 * (`DshOperationConnection`), and Python-side JSON-RPC hops.
 *
 * Also supports:
 * - Dynamic per-session callback tools (such as `loopx_operation` bridged over
 *   loopback HTTP to the owning Turn driver's `operation_tool_handler`)
 * - Live `setTools(...)` updates when a turn changes scope
 * - A stdio MCP server spec builder for runtimes that refuse HTTP MCP headers
 *   (`refusedSessionOptions.mcpServerCredentials`, e.g. `antigravity`, `devin`).
 *
 * Security invariant: reusing a persistent OAR Session NEVER reuses a previous
 * turn's authorization. Every turn issues a fresh `TurnCapabilityGrant` that is
 * immediately revoked (and its `AbortController` aborted) when the turn ends or
 * is cancelled.
 */
import { randomUUID } from "node:crypto";
import type { HostTool, HostToolResult, McpServer, ServedMcpTools } from "@botiverse/oar";

import { SqliteAuthorityStore } from "../coordination/sqlite_authority_store.ts";
import { assertLoopbackHttpUrl, postLoopbackJson } from "./loopback_http.ts";

export interface TurnCapabilityGrantInput {
  readonly goalId: string;
  readonly goalInstanceId?: string;
  readonly turnId: string;
  readonly actorId: string;
  readonly leaseEpoch?: number;
  readonly allowWrite: boolean;
  readonly sqliteAuthorityDir?: string;
}

export interface ActiveTurnGrant {
  readonly grantId: string;
  readonly goalId: string;
  readonly goalInstanceId: string | null;
  readonly turnId: string;
  readonly actorId: string;
  readonly leaseEpoch: number | null;
  readonly allowWrite: boolean;
  readonly sqliteAuthorityDir: string | null;
  revoked: boolean;
  readonly controller: AbortController;
}

export interface LoopbackCallbackToolConfig {
  readonly name: string;
  readonly description: string;
  readonly inputSchema: Readonly<Record<string, unknown>>;
  readonly callbackUrl: string;
  readonly callbackToken: string;
  readonly timeoutMs?: number;
  readonly readOnlyHint?: boolean;
}

function jsonToolResult(payload: unknown, isError = false): HostToolResult {
  return {
    content: [{ type: "text", text: JSON.stringify(payload) }],
    ...(isError ? { isError: true } : {}),
  };
}

/**
 * Create an OAR `HostTool` that forwards validated tool calls over loopback
 * HTTP (authenticated by a per-turn single-use secret header) to an in-process
 * LoopX operation handler (e.g. `managed_operation_host.operation_tool_handler`).
 *
 * Only loopback URLs (`http://127.0.0.1:<port>/...`) are accepted.
 */
export function createLoopbackCallbackTool(config: LoopbackCallbackToolConfig): HostTool {
  const parsed = assertLoopbackHttpUrl(config.callbackUrl);
  if (parsed.hostname !== "127.0.0.1") {
    throw new Error("Loopback callback tool URL must target http://127.0.0.1");
  }
  const timeoutMs = Math.max(1_000, Math.min(120_000, config.timeoutMs ?? 30_000));
  return {
    name: config.name,
    description: config.description,
    inputSchema: config.inputSchema,
    annotations: {
      title: config.name,
      readOnlyHint: config.readOnlyHint ?? false,
      openWorldHint: false,
    },
    handler: async (input, { signal }) => {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(new Error("callback_timeout")), timeoutMs);
      const linked = AbortSignal.any([signal, controller.signal]);
      try {
        const response = await postLoopbackJson(parsed, {
          headers: {
            "x-loopx-callback-token": config.callbackToken,
          },
          body: { tool: config.name, arguments: input },
          signal: linked,
        });
        if (!response.ok) {
          return jsonToolResult(
            { ok: false, error: "operation_callback_failed", status: response.status },
            true,
          );
        }
        return {
          content: [{ type: "text", text: response.text }],
        };
      } catch {
        return jsonToolResult(
          { ok: false, error: "operation_admission_rejected", execution_allowed: false },
          true,
        );
      } finally {
        clearTimeout(timer);
      }
    },
  };
}

/**
 * Build an OAR stdio `McpServer` entry for runtimes that refuse HTTP MCP
 * headers (`refusedSessionOptions.mcpServerCredentials`).
 */
export function buildStdioMcpServerSpec(options: {
  readonly name: string;
  readonly command: string;
  readonly args?: readonly string[];
  readonly env?: Readonly<Record<string, string>>;
}): McpServer {
  return {
    name: options.name,
    command: options.command,
    args: [...(options.args ?? [])],
    ...(options.env && Object.keys(options.env).length > 0 ? { env: { ...options.env } } : {}),
  };
}

/**
 * Per-session grant registry & in-process LoopX Control Plane MCP bridge.
 */
export class LoopxControlPlaneMcpBridge {
  private readonly serverName: string;
  private activeGrant: ActiveTurnGrant | null = null;
  private served: ServedMcpTools | null = null;
  private readonly extraTools: HostTool[] = [];
  private usageProvider: (() => Record<string, unknown>) | null = null;

  constructor(options: {
    readonly serverName?: string;
    readonly extraTools?: readonly HostTool[];
    readonly usageProvider?: () => Record<string, unknown>;
  } = {}) {
    this.serverName = options.serverName ?? "loopx_control_plane";
    if (options.extraTools) {
      this.extraTools.push(...options.extraTools);
    }
    this.usageProvider = options.usageProvider ?? null;
  }

  get currentGrant(): ActiveTurnGrant | null {
    return this.activeGrant;
  }

  setUsageProvider(provider: () => Record<string, unknown>): void {
    this.usageProvider = provider;
  }

  setExtraTools(tools: readonly HostTool[]): void {
    this.extraTools.length = 0;
    this.extraTools.push(...tools);
    if (this.served) {
      this.served.setTools(this.buildTools());
    }
  }

  issueTurnGrant(input: TurnCapabilityGrantInput): ActiveTurnGrant {
    this.revokeActiveGrant("superseded_by_new_turn");
    const grant: ActiveTurnGrant = {
      grantId: `grant_${randomUUID().replaceAll("-", "")}`,
      goalId: input.goalId,
      goalInstanceId: input.goalInstanceId ?? null,
      turnId: input.turnId,
      actorId: input.actorId,
      leaseEpoch: input.leaseEpoch ?? null,
      allowWrite: input.allowWrite,
      sqliteAuthorityDir: input.sqliteAuthorityDir ?? null,
      revoked: false,
      controller: new AbortController(),
    };
    this.activeGrant = grant;
    return grant;
  }

  revokeActiveGrant(reason = "turn_ended"): boolean {
    const grant = this.activeGrant;
    if (!grant || grant.revoked) return false;
    grant.revoked = true;
    grant.controller.abort(new Error(reason));
    return true;
  }

  revokeGrantIfMatching(grantId: string, reason = "turn_ended"): boolean {
    const grant = this.activeGrant;
    if (!grant || grant.grantId !== grantId || grant.revoked) return false;
    grant.revoked = true;
    grant.controller.abort(new Error(reason));
    return true;
  }

  private requireActiveGrant(
    signal: AbortSignal,
  ): { readonly ok: true; readonly grant: ActiveTurnGrant } | { readonly ok: false; readonly denied: HostToolResult } {
    const grant = this.activeGrant;
    if (!grant || grant.revoked || grant.controller.signal.aborted || signal.aborted) {
      return {
        ok: false,
        denied: jsonToolResult(
          {
            ok: false,
            error_code: "turn_capability_grant_revoked",
            message: "No active turn capability grant authorizes this tool call.",
          },
          true,
        ),
      };
    }
    return { ok: true, grant };
  }

  private buildTools(): HostTool[] {
    const builtinTools: HostTool[] = [
      {
        name: "loopx_turn_grant_status",
        description:
          "Inspect the active LoopX turn authorization scope (goal_id, turn_id, lease_epoch, allow_write).",
        inputSchema: {
          type: "object",
          properties: {},
          additionalProperties: false,
        },
        annotations: {
          title: "LoopX Turn Grant Status",
          readOnlyHint: true,
          idempotentHint: true,
          openWorldHint: false,
        },
        handler: async (_input, { signal }) => {
          const check = this.requireActiveGrant(signal);
          if (!check.ok) return check.denied;
          const { grant } = check;
          return jsonToolResult({
            ok: true,
            grant_id: grant.grantId,
            goal_id: grant.goalId,
            goal_instance_id: grant.goalInstanceId,
            turn_id: grant.turnId,
            actor_id: grant.actorId,
            lease_epoch: grant.leaseEpoch,
            allow_write: grant.allowWrite,
          });
        },
      },
      {
        name: "loopx_authority_status",
        description:
          "Read the live canonical LoopX SQLite authority head revision, cursor, and todo count in-process.",
        inputSchema: {
          type: "object",
          properties: {},
          additionalProperties: false,
        },
        annotations: {
          title: "LoopX Canonical Authority Status",
          readOnlyHint: true,
          idempotentHint: true,
          openWorldHint: false,
        },
        handler: async (_input, { signal }) => {
          const check = this.requireActiveGrant(signal);
          if (!check.ok) return check.denied;
          const { grant } = check;
          if (!grant.sqliteAuthorityDir) {
            return jsonToolResult(
              {
                ok: false,
                error_code: "authority_store_not_bound",
                message: "This turn grant has no bound SQLite authority directory.",
              },
              true,
            );
          }
          const store = new SqliteAuthorityStore(grant.sqliteAuthorityDir, grant.goalId, {
            existingOnly: true,
          });
          const snapshot = await store.readAuthoritySnapshot!();
          if (grant.revoked || signal.aborted) {
            return jsonToolResult(
              {
                ok: false,
                error_code: "turn_capability_grant_revoked",
                message: "Turn grant was revoked while reading authority status.",
              },
              true,
            );
          }
          if (snapshot.authority.status !== "loaded") {
            return jsonToolResult({
              ok: true,
              goal_id: grant.goalId,
              identity_status: snapshot.identity.status,
              authority_status: snapshot.authority.status,
            });
          }
          const head = snapshot.authority.head as Record<string, unknown>;
          const todos = Array.isArray(head.todos) ? head.todos : [];
          return jsonToolResult({
            ok: true,
            goal_id: grant.goalId,
            store_identity:
              snapshot.identity.status === "available" ? snapshot.identity.store_identity : null,
            provider_revision: snapshot.authority.provider_revision,
            cursor: snapshot.authority.cursor,
            todo_count: todos.length,
          });
        },
      },
      {
        name: "loopx_session_usage",
        description: "Inspect live OAR session token totals and context fullness for the current session.",
        inputSchema: {
          type: "object",
          properties: {},
          additionalProperties: false,
        },
        annotations: {
          title: "LoopX Live Session Usage",
          readOnlyHint: true,
          idempotentHint: true,
          openWorldHint: false,
        },
        handler: async (_input, { signal }) => {
          const check = this.requireActiveGrant(signal);
          if (!check.ok) return check.denied;
          return jsonToolResult({
            ok: true,
            ...(this.usageProvider ? this.usageProvider() : { usage: null, context_usage: null }),
          });
        },
      },
    ];

    const wrappedExtras: HostTool[] = this.extraTools.map((tool) => ({
      ...tool,
      handler: async (input, context) => {
        const check = this.requireActiveGrant(context.signal);
        if (!check.ok) return check.denied;
        const linked = AbortSignal.any([context.signal, check.grant.controller.signal]);
        return tool.handler(input, { signal: linked });
      },
    }));

    return [...builtinTools, ...wrappedExtras];
  }

  async start(): Promise<ServedMcpTools> {
    if (this.served) return this.served;
    const { serveMcpTools } = await import("@botiverse/oar");
    this.served = await serveMcpTools({
      name: this.serverName,
      instructions:
        "LoopX Control Plane tools scoped strictly to the active authorized Turn. " +
        "Authority mutations and completion verification remain owned by LoopX.",
      tools: this.buildTools(),
    });
    return this.served;
  }

  async close(): Promise<void> {
    this.revokeActiveGrant("mcp_bridge_closed");
    const active = this.served;
    this.served = null;
    if (active) {
      await active.close();
    }
  }
}
