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
import { executeCanonicalTaskLeaseAcquire } from "../coordination/task_lease_acquire.ts";
import { executeCoordinationTodoClaim } from "../coordination/todo_claim.ts";
import { executeCoordinationTodoTerminalLifecycle } from "../coordination/todo_terminal_lifecycle.ts";
import { TaskLeaseAcquireError } from "../work_items/task_lease_acquire.ts";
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

  private requireActiveWriteGrant(
    signal: AbortSignal,
  ):
    | { readonly ok: true; readonly grant: ActiveTurnGrant; readonly store: SqliteAuthorityStore }
    | { readonly ok: false; readonly denied: HostToolResult } {
    const check = this.requireActiveGrant(signal);
    if (!check.ok) return check;
    const { grant } = check;
    if (!grant.allowWrite) {
      return {
        ok: false,
        denied: jsonToolResult(
          {
            ok: false,
            error_code: "turn_write_not_permitted",
            message: "Active turn capability grant is read-only and cannot mutate canonical authority.",
          },
          true,
        ),
      };
    }
    if (!grant.sqliteAuthorityDir) {
      return {
        ok: false,
        denied: jsonToolResult(
          {
            ok: false,
            error_code: "authority_store_not_bound",
            message: "This turn grant has no bound SQLite authority directory.",
          },
          true,
        ),
      };
    }
    return {
      ok: true,
      grant,
      store: new SqliteAuthorityStore(grant.sqliteAuthorityDir, grant.goalId, {
        existingOnly: true,
      }),
    };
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
      {
        name: "loopx_authority_claim_todo",
        description:
          "Atomically claim a LoopX Todo directly against the canonical SQLite authority store in-process (requires write turn grant).",
        inputSchema: {
          type: "object",
          properties: {
            todo_id: { type: "string" },
            operation_id: { type: "string" },
            claimed_by: { type: "string" },
            registered_agents: { type: "array", items: { type: "string" } },
            expected_role: { type: "string", enum: ["agent", "user"] },
            expected_provider_revision: { type: "string" },
            dry_run: { type: "boolean" },
          },
          required: ["todo_id", "operation_id"],
          additionalProperties: false,
        },
        annotations: {
          title: "LoopX Authority Claim Todo",
          readOnlyHint: false,
          openWorldHint: false,
        },
        handler: async (rawInput, { signal }) => {
          const check = this.requireActiveWriteGrant(signal);
          if (!check.ok) return check.denied;
          const { grant, store } = check;
          const args = (rawInput && typeof rawInput === "object" ? rawInput : {}) as Record<string, unknown>;
          const todoId = typeof args.todo_id === "string" ? args.todo_id.trim() : "";
          const operationId = typeof args.operation_id === "string" ? args.operation_id.trim() : "";
          if (!todoId || !operationId) {
            return jsonToolResult(
              {
                ok: false,
                error_code: "invalid_tool_arguments",
                message: "todo_id and operation_id must be non-empty strings",
              },
              true,
            );
          }
          const claimedBy =
            typeof args.claimed_by === "string" && args.claimed_by.trim()
              ? args.claimed_by.trim()
              : grant.actorId;
          const registeredAgents = Array.isArray(args.registered_agents)
            ? args.registered_agents.filter((v): v is string => typeof v === "string")
            : [grant.actorId];
          const expectedRole =
            args.expected_role === "agent" || args.expected_role === "user"
              ? args.expected_role
              : null;
          const expectedProviderRevision =
            typeof args.expected_provider_revision === "string"
              ? args.expected_provider_revision
              : undefined;
          const result = await executeCoordinationTodoClaim(
            store,
            {
              goal_id: grant.goalId,
              todo_id: todoId,
              claimed_by: claimedBy,
              actor_agent_id: grant.actorId,
              expected_role: expectedRole,
              registered_agents: registeredAgents,
              operation_id: operationId,
              ...(expectedProviderRevision !== undefined
                ? { expected_provider_revision: expectedProviderRevision }
                : {}),
              dry_run: args.dry_run === true,
              now: new Date(),
            },
            async () => !grant.revoked && !grant.controller.signal.aborted && !signal.aborted,
          );
          const ok =
            result.status === "applied" ||
            result.status === "replayed" ||
            result.status === "dry_run";
          return jsonToolResult({ ok, result }, !ok);
        },
      },
      {
        name: "loopx_authority_acquire_task_lease",
        description:
          "Acquire or verify a canonical LoopX task write-scope lease directly against SQLite authority in-process (requires write turn grant).",
        inputSchema: {
          type: "object",
          properties: {
            todo_id: { type: "string" },
            idempotency_key: { type: "string" },
            write_scopes: { type: "array", items: { type: "string" } },
            expected_version: { type: ["integer", "null"] },
            ttl_seconds: { type: ["integer", "null"] },
            owner: { type: "string" },
            registered_agents: { type: "array", items: { type: "string" } },
          },
          required: ["todo_id", "idempotency_key", "write_scopes"],
          additionalProperties: false,
        },
        annotations: {
          title: "LoopX Authority Acquire Task Lease",
          readOnlyHint: false,
          openWorldHint: false,
        },
        handler: async (rawInput, { signal }) => {
          const check = this.requireActiveWriteGrant(signal);
          if (!check.ok) return check.denied;
          const { grant, store } = check;
          const args = (rawInput && typeof rawInput === "object" ? rawInput : {}) as Record<string, unknown>;
          const todoId = typeof args.todo_id === "string" ? args.todo_id.trim() : "";
          const idempotencyKey =
            typeof args.idempotency_key === "string" ? args.idempotency_key.trim() : "";
          const writeScopes = Array.isArray(args.write_scopes)
            ? args.write_scopes.filter((v): v is string => typeof v === "string")
            : [];
          if (!todoId || !idempotencyKey || writeScopes.length === 0) {
            return jsonToolResult(
              {
                ok: false,
                error_code: "invalid_tool_arguments",
                message: "todo_id, idempotency_key, and non-empty write_scopes are required",
              },
              true,
            );
          }
          const owner =
            typeof args.owner === "string" && args.owner.trim() ? args.owner.trim() : grant.actorId;
          const registeredAgents = Array.isArray(args.registered_agents)
            ? args.registered_agents.filter((v): v is string => typeof v === "string")
            : [owner];
          const expectedVersion =
            typeof args.expected_version === "number" ? args.expected_version : null;
          const ttlSeconds = typeof args.ttl_seconds === "number" ? args.ttl_seconds : 300;
          const result = await executeCanonicalTaskLeaseAcquire(
            store,
            {
              goal_id: grant.goalId,
              todo_id: todoId,
              owner,
              idempotency_key: idempotencyKey,
              expected_version: expectedVersion,
              ttl_seconds: ttlSeconds,
              write_scopes: writeScopes,
              registered_agents: registeredAgents,
              now: new Date(),
            },
            async () => {
              if (grant.revoked || grant.controller.signal.aborted || signal.aborted) {
                throw new TaskLeaseAcquireError(
                  "turn_capability_grant_revoked",
                  "Turn capability grant was revoked before task lease commit.",
                );
              }
            },
          );
          const ok = result.status === "applied" || result.status === "replayed";
          return jsonToolResult({ ok, result }, !ok);
        },
      },
      {
        name: "loopx_authority_settle_todo_terminal",
        description:
          "Settle a LoopX Todo terminal lifecycle transition (complete or supersede) directly against SQLite authority in-process (requires write turn grant).",
        inputSchema: {
          type: "object",
          properties: {
            todo_id: { type: "string" },
            command: { type: "string", enum: ["complete", "supersede"] },
            operation_id: { type: "string" },
            expected_role: { type: "string", enum: ["agent", "user"] },
            registered_agents: { type: "array", items: { type: "string" } },
            note: { type: ["string", "null"] },
            evidence: { type: ["string", "null"] },
            reason: { type: ["string", "null"] },
            lease_idempotency_key: { type: ["string", "null"] },
            lease_expected_version: { type: ["integer", "null"] },
            clear_claim: { type: "boolean" },
            dry_run: { type: "boolean" },
          },
          required: ["todo_id", "command", "operation_id"],
          additionalProperties: false,
        },
        annotations: {
          title: "LoopX Authority Settle Todo Terminal",
          readOnlyHint: false,
          openWorldHint: false,
        },
        handler: async (rawInput, { signal }) => {
          const check = this.requireActiveWriteGrant(signal);
          if (!check.ok) return check.denied;
          const { grant, store } = check;
          const args = (rawInput && typeof rawInput === "object" ? rawInput : {}) as Record<string, unknown>;
          const todoId = typeof args.todo_id === "string" ? args.todo_id.trim() : "";
          const operationId = typeof args.operation_id === "string" ? args.operation_id.trim() : "";
          const command =
            args.command === "complete" || args.command === "supersede" ? args.command : null;
          if (!todoId || !operationId || !command) {
            return jsonToolResult(
              {
                ok: false,
                error_code: "invalid_tool_arguments",
                message: "todo_id, operation_id, and command ('complete'|'supersede') are required",
              },
              true,
            );
          }
          const expectedRole =
            args.expected_role === "agent" || args.expected_role === "user"
              ? args.expected_role
              : "agent";
          const registeredAgents = Array.isArray(args.registered_agents)
            ? args.registered_agents.filter((v): v is string => typeof v === "string")
            : [grant.actorId];
          const result = await executeCoordinationTodoTerminalLifecycle(
            store,
            {
              goal_id: grant.goalId,
              todo_id: todoId,
              command,
              operation_identity: { kind: "explicit", operation_id: operationId },
              requested_completion_turn_key: null,
              expected_role: expectedRole,
              actor_agent_id: grant.actorId,
              registered_agents: registeredAgents,
              lifecycle_grants: [],
              authority_reason: null,
              decision_outcome: null,
              lease_idempotency_key:
                typeof args.lease_idempotency_key === "string" && args.lease_idempotency_key.trim()
                  ? args.lease_idempotency_key.trim()
                  : null,
              lease_expected_version:
                typeof args.lease_expected_version === "number" ? args.lease_expected_version : null,
              allow_user_gate_auto_acquire: false,
              requested_no_followup: false,
              requested_completion_identity_source: null,
              linked_successor_todo_ids: [],
              successor_intents: [],
              note: typeof args.note === "string" ? args.note : null,
              evidence: typeof args.evidence === "string" ? args.evidence : null,
              reason: typeof args.reason === "string" ? args.reason : null,
              clear_claim: args.clear_claim !== false,
              validation_declaration: null,
              validation_receipt: null,
              completion_policy_request: null,
              dry_run: args.dry_run === true,
              now: new Date(),
            },
            async () => !grant.revoked && !grant.controller.signal.aborted && !signal.aborted,
          );
          const ok =
            result.status === "applied" ||
            result.status === "replayed" ||
            result.status === "dry_run";
          return jsonToolResult({ ok, result }, !ok);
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
