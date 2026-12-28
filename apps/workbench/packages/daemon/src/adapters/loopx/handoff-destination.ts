/** Pure shared projection. Core rechecks capability, session version and permission on transfer. */
type Row = Record<string, unknown>;

export function modelValue(value: unknown): value is string {
  return typeof value === 'string' && !!value.trim() && [...value].length <= 160 && !/[\x00-\x1f]/.test(value);
}

// Ordered Core permission vocabulary, shared by the attached reader and managed session.
export const modes = ['read_only', 'workspace_write', 'unrestricted_explicit'] as const;
export type PermissionMode = typeof modes[number];

export function knownPermission(mode: unknown): mode is PermissionMode {
  return modes.some(value => value === mode);
}

export function permissions(row: Row) {
  const supported = row.managed_handoff_permissions;
  if (!Array.isArray(supported) || !supported.length || !supported.every(knownPermission)) return;
  const ordered = modes.filter(value => supported.includes(value));
  if (ordered.length === supported.length && ordered[0] === row.managed_handoff_permission) return ordered;
}

function choose(current: PermissionMode, supported: PermissionMode[]) {
  if (supported.includes(current)) return current;
  if (modes.indexOf(current) < modes.indexOf(supported[0])) return supported[0];
  const highest = supported[supported.length - 1];
  if (modes.indexOf(current) > modes.indexOf(highest)) return highest;
  // A gap between two supported levels is not permission to upgrade.
}

export interface HandoffDestination {
  from: string;
  id: string;
  label: string;
  supported: boolean;
  available: boolean;
  unrestricted: boolean;
  subscriptions: boolean;
  currentPermission: PermissionMode;
  permissionMode: PermissionMode;
  permissions?: PermissionMode[];
  reviewed: boolean;
  lowersPermission: boolean;
  inPlace?: boolean;
}

function nativeDestination(row: Row) {
  if (row.agent_id === 'codex') return row.source === 'builtin' && row.adapter_kind === 'codex_app_server'
    && row.trust_scope === 'read_only' && row.managed_unrestricted_available !== true;
  if (row.agent_id === 'claude-code') return row.source === 'builtin' && row.adapter_kind === 'claude_code_cli'
    && row.trust_scope === 'read_only' && row.oar_runtime_id === 'claude';
  return row.source === 'builtin_oar' && row.adapter_kind === 'oar_runtime' && row.trust_scope === 'unrestricted_native'
    && modelValue(row.agent_id) && row.oar_runtime_id === (row.agent_id === 'agy-cli' ? 'antigravity' : row.agent_id);
}

export function supportsTurnPrecondition(adapters?: Row[]): boolean {
  const readers = adapters?.filter(row => row.agent_id === 'codex');
  return readers?.length === 1 && nativeDestination(readers[0]) && readers[0].supports_turn_precondition === true;
}

/** A registered endpoint must never inherit the authority of a similarly named built-in. */
export function handoffDestinations(from: string, adapters: unknown, requiredMode?: unknown): HandoffDestination[] {
  if (!Array.isArray(adapters)) return [];
  const rows = adapters.filter((row): row is Row => !!row && typeof row === 'object');
  const sources = rows.filter(row => row.agent_id === from);
  const source = sources[0];
  if (sources.length !== 1 || !nativeDestination(source) || source.managed_session_supported !== true) return [];
  const sourceModes = permissions(source);
  if (!sourceModes || source.managed_handoff_supported !== true) return [];
  const currentPermission = requiredMode === undefined && sourceModes.length === 1 ? sourceModes[0] : requiredMode;
  if (!knownPermission(currentPermission)) return [];
  const destinations: HandoffDestination[] = [];
  const inPlaceDestinations: HandoffDestination[] = [];
  for (const row of rows) {
    const id = row.agent_id;
    if (row.managed_handoff_supported !== true || !modelValue(id) || !nativeDestination(row)
      || rows.filter(other => other.agent_id === id).length !== 1) continue;
    const levels = permissions(row);
    const codex = id === 'codex' && levels?.includes('workspace_write');
    // Preview the matching tier. A full-access transfer still requires explicit confirmation.
    const permissionMode: PermissionMode | undefined = levels && choose(currentPermission, levels);
    if (!permissionMode) continue;
    const reviewed = row.source === 'builtin_oar' || row.agent_id === 'claude-code';
    const unrestricted = permissionMode === 'unrestricted_explicit';
    // Codex exposes per-task tiers, independently of the native OAR launch flag.
    if (unrestricted && !reviewed && !(codex && currentPermission === permissionMode)) continue;
    const supported = row.managed_session_supported === true && row.tool_calls === true;
    const available = supported && (reviewed && unrestricted ? row.managed_unrestricted_available === true
      && (row.available === true || (row.available === false && row.unavailable_reason === 'oar_read_only_unavailable'))
      : row.available === true);
    const inPlace = id === from;
    (inPlace ? inPlaceDestinations : destinations).push({ from, id, label: modelValue(row.display_name) ? row.display_name : id,
      available, supported, currentPermission, permissionMode, unrestricted, reviewed,
      ...(codex && levels && levels.length > 1 ? { permissions: levels } : {}),
      lowersPermission: modes.indexOf(currentPermission) > modes.indexOf(permissionMode),
      subscriptions: !reviewed && row.managed_subscription_supported === true,
      ...(inPlace ? { inPlace: true } : {}) });
  }
  return [...destinations, ...inPlaceDestinations];
}

export function permissionRequest(goalId: string, instance: string | null, member: string, updatedAt: string, mode: PermissionMode) {
  return { goal_id: goalId, goal_instance_id: instance, managed_agent_id: member, if_session_updated_at: updatedAt,
    from_executor: 'codex', executor: 'codex', permission_only: true, if_permission_mode: mode,
    confirm_unrestricted: mode === 'unrestricted_explicit' };
}

export interface TransferSelection {
  executor: string;
  model: string;
  effort: string | null;
  permissionMode: PermissionMode;
  confirmUnrestricted: boolean;
}

/** Shared admission states from Core's continuation preflight. */
export function preparedContinuationState(state: unknown) {
  return state === 'eligible' || state === 'waiting' || state === 'scheduled';
}

export function transferRequest(
  goalId: string, instance: string | null, member: string, from: string,
  updatedAt: string, destination: TransferSelection, subscriptionSlot?: string,
) {
  return {
    goal_id: goalId, goal_instance_id: instance, managed_agent_id: member,
    if_session_updated_at: updatedAt, from_executor: from, executor: destination.executor,
    agent_model_id: destination.model, agent_reasoning_effort: destination.effort,
    if_permission_mode: destination.permissionMode, confirm_unrestricted: destination.confirmUnrestricted, ...(subscriptionSlot && { subscription_slot: subscriptionSlot }),
  };
}
