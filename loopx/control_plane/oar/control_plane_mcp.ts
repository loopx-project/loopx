/**
 * In-process LoopX Control Plane MCP server backed by OAR's `serveMcpTools`.
 *
 * Exposes session/turn-scoped control-plane tools directly over loopback HTTP
 * MCP (authenticated by OAR) and calls LoopX's TypeScript authority
 * stores directly in-process — eliminating per-tool CLI forks and Python hops.
 *
 * Security invariant: reusing a persistent OAR Session NEVER reuses a previous
 * turn's authorization. Every turn issues a fresh `TurnCapabilityGrant` that is
 * immediately revoked (and its `AbortController` aborted) when the turn ends or
 * is cancelled.
 */
import { randomUUID } from "node:crypto";
import type { HostTool, HostToolResult, ServedMcpTools } from "@botiverse/oar";

import { SqliteAuthorityStore } from "../coordination/sqlite_authority_store.ts";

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

function jsonToolResult(payload: unknown, isError = false): HostToolResult {
  return {
    content: [{ type: "text", text: JSON.stringify(payload) }],
    ...(isError ? { isError: true } : {}),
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

  constructor(options: { readonly serverName?: string; readonly extraTools?: readonly HostTool[] } = {}) {
    this.serverName = options.serverName ?? "loopx_control_plane";
    if (options.extraTools) {
      this.extraTools.push(...options.extraTools);
    }
  }

  get currentGrant(): ActiveTurnGrant | null {
    return this.activeGrant;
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
