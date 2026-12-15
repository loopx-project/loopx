/** Pure shared projection. Core rechecks capability, session version and permission on transfer. */
type Row = Record<string, unknown>;

export function modelValue(value: unknown): value is string {
  return typeof value === 'string' && !!value.trim() && [...value].length <= 160 && !/[\x00-\x1f]/.test(value);
}

export interface HandoffDestination {
  from: string;
  id: string;
  label: string;
  supported: boolean;
  available: boolean;
  unrestricted: boolean;
  subscriptions: boolean;
  legacy: boolean;
}

function nativeDestination(row: Row) {
  if (row.agent_id === 'codex') return row.source === 'builtin' && row.adapter_kind === 'codex_app_server'
    && row.trust_scope === 'read_only' && row.managed_unrestricted_available !== true;
  return row.source === 'builtin_oar' && row.adapter_kind === 'oar_runtime' && row.trust_scope === 'unrestricted_native'
    && modelValue(row.agent_id) && row.oar_runtime_id === (row.agent_id === 'agy-cli' ? 'antigravity' : row.agent_id);
}

export function supportsTurnPrecondition(adapters?: Row[]): boolean {
  const readers = adapters?.filter(row => row.agent_id === 'codex');
  return readers?.length === 1 && nativeDestination(readers[0]) && readers[0].supports_turn_precondition === true;
}

/** A registered endpoint must never inherit the authority of a similarly named built-in. */
export function handoffDestinations(from: string, adapters: unknown): HandoffDestination[] {
  if (!Array.isArray(adapters)) return [];
  const rows = adapters.filter((row): row is Row => !!row && typeof row === 'object');
  const sources = rows.filter(row => row.agent_id === from);
  const source = sources[0];
  if (sources.length !== 1 || !nativeDestination(source) || source.managed_session_supported !== true) return [];
  const enabled = rows.filter(row => row.managed_handoff_supported === true);
  // The first capability version signalled one edge only on its destination.
  const legacy = from === 'codex' && !('managed_handoff_supported' in source)
    && enabled.length === 1 && enabled[0].agent_id === 'agy-cli';
  if (!legacy && source.managed_handoff_supported !== true) return [];
  const destinations: HandoffDestination[] = [];
  for (const row of enabled) {
    const id = row.agent_id;
    if (id === from || !modelValue(id) || !nativeDestination(row)
      || rows.filter(other => other.agent_id === id).length !== 1) continue;
    const supported = row.managed_session_supported === true && row.tool_calls === true;
    const unrestricted = row.source === 'builtin_oar';
    const available = supported && (unrestricted ? row.managed_unrestricted_available === true
      && (row.available === true || (row.available === false && row.unavailable_reason === 'oar_read_only_unavailable'))
      : row.available === true);
    destinations.push({ from, id, label: modelValue(row.display_name) ? row.display_name : id,
      available, supported, unrestricted, subscriptions: !unrestricted && row.managed_subscription_supported === true, legacy });
  }
  return destinations;
}

export interface TransferSelection {
  executor: string;
  model: string;
  effort: string | null;
  confirmUnrestricted: boolean;
}

export function transferRequest(
  goalId: string, instance: string | null, member: string, from: string,
  updatedAt: string, destination: TransferSelection, subscriptionSlot?: string,
) {
  return {
    goal_id: goalId, goal_instance_id: instance, managed_agent_id: member,
    if_session_updated_at: updatedAt, from_executor: from, executor: destination.executor,
    agent_model_id: destination.model, agent_reasoning_effort: destination.effort,
    confirm_unrestricted: destination.confirmUnrestricted, ...(subscriptionSlot && { subscription_slot: subscriptionSlot }),
  };
}
