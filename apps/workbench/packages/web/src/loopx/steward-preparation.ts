/** Workbench projection of Core's existing identity-only preparation contract. */
import { callBridge, parsePrivateConnections, type LarkBridgeConnection } from './lark-bridge';
import { t } from '../i18n';
import { getLoopxHostId } from './host-url';

const path = '/api/chat/lark/private-conversations';
export interface StewardPreparationPlan {
  plan_id: string;
  binding_id: string;
  session_id: string;
  goal_id: string;
  agent_id: string;
  already_prepared: boolean;
}
const record = (v: unknown): Record<string, unknown> => v !== null && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : {};

export function parsePreparationPlan(payload: unknown, bindingId: string): StewardPreparationPlan {
  const raw = record(payload), plan = record(raw.plan);
  if (raw.ok !== true || raw.applied !== false || plan.schema_version !== 'loopx_steward_managed_mode_plan_v0'
    || plan.binding_id !== bindingId || typeof plan.plan_id !== 'string' || !/^[a-f0-9]{64}$/.test(plan.plan_id)
    || typeof plan.session_id !== 'string' || !/^[a-f0-9]{32}$/.test(plan.session_id)
    || typeof plan.goal_id !== 'string' || !plan.goal_id || typeof plan.agent_id !== 'string' || !plan.agent_id
    || typeof plan.already_prepared !== 'boolean' || plan.model_invoked !== false
    || plan.scheduling_enabled !== false || plan.execution_authority_granted !== false) {
    throw new Error(t('loopx.prepare.invalidPreview'));
  }
  return { plan_id: plan.plan_id, binding_id: bindingId, session_id: plan.session_id,
    goal_id: plan.goal_id, agent_id: plan.agent_id, already_prepared: plan.already_prepared };
}

export function preparedIdentityMatches(connection: LarkBridgeConnection, plan: StewardPreparationPlan): boolean {
  const actor = connection.managedSteward;
  return connection.bindingId === plan.binding_id && actor?.available === true && actor.prepared
    && actor.goalId === plan.goal_id && actor.agentId === plan.agent_id && actor.sessionId === plan.session_id;
}

/** Pin the route, not just the token. Readback stays on this actor even if an issued write loses its response. */
export function stewardPreparationClient(token: string | undefined, hostId: string | null, bindingId: string) {
  const current = () => {
    if (getLoopxHostId() !== hostId) throw new Error(t('loopx.prepare.changed'));
  };
  const request = (suffix: string, body?: object) => callBridge<unknown>(token, path + suffix, {
    signal: AbortSignal.timeout(20_000),
    ...(body ? { method: 'POST', body: JSON.stringify(body) } : {}),
  }, hostId);
  return {
    async read() {
      const snapshot = parsePrivateConnections(await request(''));
      const matches = snapshot.connections.filter(c => c.bindingId === bindingId);
      if (matches.length !== 1 || matches[0]!.contextKind !== 'steward' || matches[0]!.audience !== 'owner'
        || matches[0]!.grant !== 'portfolio_read') throw new Error(t('loopx.prepare.connectionUnavailable'));
      return { revision: snapshot.revision, connection: matches[0]! };
    },
    async preview() {
      current();
      const result = await request('/managed-steward', { binding_id: bindingId, execute: false });
      current();
      return parsePreparationPlan(result, bindingId);
    },
    async apply(plan: StewardPreparationPlan) {
      current();
      if (plan.binding_id !== bindingId) throw new Error(t('loopx.prepare.changed'));
      // No inferred session, authority, schedule or retry. Core revalidates this exact plan.
      const raw = record(await request('/managed-steward', {
        binding_id: bindingId, session_id: plan.session_id, plan_id: plan.plan_id, execute: true,
      }));
      if (raw.ok !== true || raw.applied !== true) throw new Error(t('loopx.prepare.notConfirmed'));
    },
  };
}
