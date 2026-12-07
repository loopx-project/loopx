/**
 * Shared Dispatch Presets schema, persistence sanitization, built-in recommendation synthesis,
 * and resolution order (`thread default -> global default -> custom -> built-in`).
 * Imported by both daemon (SQLite `hub_settings` + `steward-dispatch.ts`) and web UI.
 */

export const DISPATCH_PRESET_PERMISSION_MODES = ['read_only', 'ask', 'auto_edit', 'full_access'] as const;
export type DispatchPresetPermissionMode = (typeof DISPATCH_PRESET_PERMISSION_MODES)[number];

export interface DispatchPreset {
  id: string;
  name: string;
  agent: string;
  model: string | null;
  effort: string | null;
  permissionMode: DispatchPresetPermissionMode;
  builtin?: boolean;
  createdAt?: string;
  updatedAt?: string;
}

export interface DispatchPresetSettings {
  customPresets: DispatchPreset[];
  globalDefaultPresetId: string | null;
  threadDefaults: Record<string, string>;
  /** Snapshot of resolved model/effort/permission for pinned built-in preset IDs (`builtin:<agent>`). */
  builtinSnapshots?: Record<string, { agent: string; model: string | null; effort: string | null; permissionMode: DispatchPresetPermissionMode }>;
  /** Per-thread remembered direct-dispatch flags (enabled when user remembers a thread default). */
  autoDispatchByThread?: Record<string, boolean>;
  autoDispatchWithPreset: boolean;
}

export interface DispatchPresetPatch {
  upsertPreset?: {
    id?: string;
    name: string;
    agent: string;
    model?: string | null;
    effort?: string | null;
    permissionMode?: DispatchPresetPermissionMode;
  };
  deletePresetId?: string;
  globalDefaultPresetId?: string | null;
  threadDefault?: { threadId: string; presetId: string | null };
  threadAutoDispatch?: { threadId: string; enabled: boolean };
  builtinSnapshot?: {
    id: string;
    agent: string;
    model?: string | null;
    effort?: string | null;
    permissionMode?: DispatchPresetPermissionMode;
  };
  autoDispatchWithPreset?: boolean;
}

export const DISPATCH_PRESETS_SETTING_KEY = 'dispatch.presets';

export const EMPTY_DISPATCH_PRESET_SETTINGS: DispatchPresetSettings = {
  customPresets: [],
  globalDefaultPresetId: null,
  threadDefaults: {},
  builtinSnapshots: {},
  autoDispatchByThread: {},
  autoDispatchWithPreset: false,
};

export const BUILTIN_PRESET_PREFIX = 'builtin:';

const MAX_CUSTOM_PRESETS = 50;
const MAX_THREAD_DEFAULTS = 400;

const isRecord = (v: unknown): v is Record<string, unknown> =>
  Boolean(v && typeof v === 'object' && !Array.isArray(v));

const cleanStr = (v: unknown, maxLen = 120): string | null => {
  if (typeof v !== 'string') return null;
  const trimmed = v.trim();
  if (!trimmed) return null;
  return trimmed.slice(0, maxLen);
};

export function normalizePresetPermissionMode(
  value: unknown,
  fallback: DispatchPresetPermissionMode = 'auto_edit',
): DispatchPresetPermissionMode {
  if (
    value === 'read_only' ||
    value === 'ask' ||
    value === 'auto_edit' ||
    value === 'full_access'
  ) {
    return value;
  }
  return fallback;
}

export function builtinPresetId(agentId: string): string {
  return `${BUILTIN_PRESET_PREFIX}${agentId}`;
}

export function parseBuiltinPresetAgentId(presetId: string | null | undefined): string | null {
  if (!presetId || !presetId.startsWith(BUILTIN_PRESET_PREFIX)) return null;
  const agent = presetId.slice(BUILTIN_PRESET_PREFIX.length).trim();
  return agent || null;
}

export function readDispatchPresetSettings(raw: unknown): DispatchPresetSettings {
  if (!isRecord(raw)) {
    return {
      ...EMPTY_DISPATCH_PRESET_SETTINGS,
      customPresets: [],
      threadDefaults: {},
      builtinSnapshots: {},
      autoDispatchByThread: {},
    };
  }
  const seenIds = new Set<string>();
  const customPresets: DispatchPreset[] = [];
  if (Array.isArray(raw.customPresets)) {
    for (const entry of raw.customPresets) {
      if (customPresets.length >= MAX_CUSTOM_PRESETS) break;
      if (!isRecord(entry)) continue;
      const id = cleanStr(entry.id, 80);
      const name = cleanStr(entry.name, 80);
      const agent = cleanStr(entry.agent, 64);
      if (!id || !name || !agent || id.startsWith(BUILTIN_PRESET_PREFIX) || seenIds.has(id)) continue;
      seenIds.add(id);
      customPresets.push({
        id,
        name,
        agent,
        model: cleanStr(entry.model, 120),
        effort: cleanStr(entry.effort, 32),
        permissionMode: normalizePresetPermissionMode(entry.permissionMode, 'auto_edit'),
        builtin: false,
        ...(cleanStr(entry.createdAt, 64) ? { createdAt: cleanStr(entry.createdAt, 64)! } : {}),
        ...(cleanStr(entry.updatedAt, 64) ? { updatedAt: cleanStr(entry.updatedAt, 64)! } : {}),
      });
    }
  }

  const threadDefaults: Record<string, string> = {};
  if (isRecord(raw.threadDefaults)) {
    const entries = Object.entries(raw.threadDefaults).slice(-MAX_THREAD_DEFAULTS);
    for (const [threadId, presetId] of entries) {
      const cleanThread = cleanStr(threadId, 128);
      const cleanPreset = cleanStr(presetId, 80);
      if (cleanThread && cleanPreset) {
        threadDefaults[cleanThread] = cleanPreset;
      }
    }
  }

  const builtinSnapshots: NonNullable<DispatchPresetSettings['builtinSnapshots']> = {};
  if (isRecord(raw.builtinSnapshots)) {
    for (const [presetId, snap] of Object.entries(raw.builtinSnapshots)) {
      const cleanId = cleanStr(presetId, 80);
      if (!cleanId || !cleanId.startsWith(BUILTIN_PRESET_PREFIX) || !isRecord(snap)) continue;
      const agent = cleanStr(snap.agent, 64) ?? parseBuiltinPresetAgentId(cleanId);
      if (!agent) continue;
      builtinSnapshots[cleanId] = {
        agent,
        model: cleanStr(snap.model, 120),
        effort: cleanStr(snap.effort, 32),
        permissionMode: normalizePresetPermissionMode(snap.permissionMode, 'auto_edit'),
      };
    }
  }

  const autoDispatchByThread: Record<string, boolean> = {};
  if (isRecord(raw.autoDispatchByThread)) {
    const entries = Object.entries(raw.autoDispatchByThread).slice(-MAX_THREAD_DEFAULTS);
    for (const [threadId, enabled] of entries) {
      const cleanThread = cleanStr(threadId, 128);
      if (cleanThread && enabled === true) {
        autoDispatchByThread[cleanThread] = true;
      }
    }
  }

  return {
    customPresets,
    globalDefaultPresetId: cleanStr(raw.globalDefaultPresetId, 80),
    threadDefaults,
    builtinSnapshots,
    autoDispatchByThread,
    autoDispatchWithPreset: raw.autoDispatchWithPreset === true,
  };
}

export function applyDispatchPresetPatch(
  current: DispatchPresetSettings,
  patch: DispatchPresetPatch,
  nowIso = new Date().toISOString(),
): DispatchPresetSettings {
  let customPresets = [...current.customPresets];
  let globalDefaultPresetId = current.globalDefaultPresetId;
  const threadDefaults = { ...current.threadDefaults };
  const builtinSnapshots = { ...(current.builtinSnapshots ?? {}) };
  const autoDispatchByThread = { ...(current.autoDispatchByThread ?? {}) };
  let autoDispatchWithPreset = current.autoDispatchWithPreset;

  if (patch.upsertPreset) {
    const name = cleanStr(patch.upsertPreset.name, 80);
    const agent = cleanStr(patch.upsertPreset.agent, 64);
    if (name && agent) {
      const requestedId = cleanStr(patch.upsertPreset.id, 80);
      const id =
        requestedId && !requestedId.startsWith(BUILTIN_PRESET_PREFIX)
          ? requestedId
          : `preset_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
      const existingIdx = customPresets.findIndex((p) => p.id === id);
      const nextPreset: DispatchPreset = {
        id,
        name,
        agent,
        model: cleanStr(patch.upsertPreset.model, 120),
        effort: cleanStr(patch.upsertPreset.effort, 32),
        permissionMode: normalizePresetPermissionMode(patch.upsertPreset.permissionMode, 'auto_edit'),
        builtin: false,
        createdAt: existingIdx >= 0 ? (customPresets[existingIdx]!.createdAt ?? nowIso) : nowIso,
        updatedAt: nowIso,
      };
      if (existingIdx >= 0) {
        customPresets[existingIdx] = nextPreset;
      } else {
        customPresets = [...customPresets.slice(-(MAX_CUSTOM_PRESETS - 1)), nextPreset];
      }
    }
  }

  if (patch.deletePresetId) {
    const targetId = patch.deletePresetId.trim();
    customPresets = customPresets.filter((p) => p.id !== targetId);
    if (globalDefaultPresetId === targetId) globalDefaultPresetId = null;
    for (const [tid, pid] of Object.entries(threadDefaults)) {
      if (pid === targetId) {
        delete threadDefaults[tid];
        delete autoDispatchByThread[tid];
      }
    }
  }

  if (patch.globalDefaultPresetId !== undefined) {
    globalDefaultPresetId = cleanStr(patch.globalDefaultPresetId, 80);
  }

  if (patch.threadDefault) {
    const tid = cleanStr(patch.threadDefault.threadId, 128);
    if (tid) {
      const pid = cleanStr(patch.threadDefault.presetId, 80);
      if (pid) {
        threadDefaults[tid] = pid;
      } else {
        delete threadDefaults[tid];
        delete autoDispatchByThread[tid];
      }
    }
  }

  if (patch.threadAutoDispatch) {
    const tid = cleanStr(patch.threadAutoDispatch.threadId, 128);
    if (tid) {
      if (patch.threadAutoDispatch.enabled === true) {
        autoDispatchByThread[tid] = true;
      } else {
        delete autoDispatchByThread[tid];
      }
    }
  }

  if (patch.builtinSnapshot) {
    const snapId = cleanStr(patch.builtinSnapshot.id, 80);
    const snapAgent = cleanStr(patch.builtinSnapshot.agent, 64) ?? parseBuiltinPresetAgentId(snapId);
    if (snapId && snapId.startsWith(BUILTIN_PRESET_PREFIX) && snapAgent) {
      builtinSnapshots[snapId] = {
        agent: snapAgent,
        model: cleanStr(patch.builtinSnapshot.model, 120),
        effort: cleanStr(patch.builtinSnapshot.effort, 32),
        permissionMode: normalizePresetPermissionMode(patch.builtinSnapshot.permissionMode, 'auto_edit'),
      };
    }
  }

  if (patch.autoDispatchWithPreset !== undefined) {
    autoDispatchWithPreset = patch.autoDispatchWithPreset === true;
  }

  // Keep threadDefaults and autoDispatchByThread bounded.
  const keys = Object.keys(threadDefaults);
  if (keys.length > MAX_THREAD_DEFAULTS) {
    for (const staleKey of keys.slice(0, keys.length - MAX_THREAD_DEFAULTS)) {
      delete threadDefaults[staleKey];
      delete autoDispatchByThread[staleKey];
    }
  }
  const autoKeys = Object.keys(autoDispatchByThread);
  if (autoKeys.length > MAX_THREAD_DEFAULTS) {
    for (const staleKey of autoKeys.slice(0, autoKeys.length - MAX_THREAD_DEFAULTS)) {
      delete autoDispatchByThread[staleKey];
    }
  }

  return {
    customPresets,
    globalDefaultPresetId,
    threadDefaults,
    builtinSnapshots,
    autoDispatchByThread,
    autoDispatchWithPreset,
  };
}

export interface DispatchAgentDescriptor {
  id: string;
  label: string;
  adapter?: string;
  available: boolean;
  hidden?: boolean;
  capabilities?: {
    effortLevels?: string[];
    permissionModes?: string[];
    defaultPermissionMode?: string;
  };
}

export interface DispatchModelOption {
  id: string;
  label?: string;
  name?: string;
  default?: boolean;
  efforts?: string[];
}

const RECOMMENDED_AGENT_ORDER = ['agy', 'claude', 'codex', 'traex', 'zcode', 'pi', 'dsh'];

function modelDisplayName(m: DispatchModelOption): string {
  return m.label || m.name || m.id;
}

function pickRecommendedModel(
  agent: DispatchAgentDescriptor,
  models: readonly DispatchModelOption[],
): DispatchModelOption | null {
  if (models.length === 0) return null;
  const kind = (agent.adapter ?? agent.id).toLowerCase();
  if (kind === 'claude') {
    const opus = models.find((m) => /\bopus\b/i.test(m.id) || /\bopus\b/i.test(modelDisplayName(m)));
    if (opus) return opus;
  }
  const explicitDefault = models.find((m) => m.default);
  if (explicitDefault) return explicitDefault;
  return models[0] ?? null;
}

function pickRecommendedEffort(
  agent: DispatchAgentDescriptor,
  model: DispatchModelOption | null,
): string | null {
  const levels = (model?.efforts && model.efforts.length > 0)
    ? model.efforts
    : (agent.capabilities?.effortLevels ?? []);
  if (levels.length === 0) return null;
  const kind = (agent.adapter ?? agent.id).toLowerCase();
  const preferred = kind === 'agy' ? ['high', 'medium', 'low'] : ['medium', 'high', 'low'];
  for (const level of preferred) {
    if (levels.includes(level)) return level;
  }
  return levels[0] ?? null;
}

/**
 * Returns the dispatch permission modes supported by an agent based on its declared
 * `capabilities.permissionModes` (aligned with `StewardDispatchService.permissionModeFor`):
 * - Undeclared `permissionModes`: allows all four modes (backward-compatible partial descriptors).
 * - Empty `permissionModes: []` (e.g. pi/zcode/dsh): only `auto_edit` (default execution without mode flag).
 * - Non-empty `permissionModes`: declared modes, plus `read_only` whenever `read_only` or `ask` is supported.
 */
export function supportedDispatchPermissionModes(
  agent: Pick<DispatchAgentDescriptor, 'capabilities'> | null | undefined,
): DispatchPresetPermissionMode[] {
  const declared = agent?.capabilities?.permissionModes;
  if (declared === undefined) {
    return ['auto_edit', 'ask', 'full_access', 'read_only'];
  }
  if (declared.length === 0) {
    return ['auto_edit'];
  }
  const out: DispatchPresetPermissionMode[] = [];
  if (declared.includes('auto_edit')) out.push('auto_edit');
  if (declared.includes('ask')) out.push('ask');
  if (declared.includes('full_access')) out.push('full_access');
  if (declared.includes('read_only') || declared.includes('ask')) out.push('read_only');
  if (out.length > 0) return out;
  return [normalizePresetPermissionMode(agent?.capabilities?.defaultPermissionMode, 'auto_edit')];
}

/**
 * Coerces a requested permission mode to the nearest compatible mode supported by `agent`
 * so switching presets/agents in the Plan Card never sends an unsupported permission combination.
 */
export function normalizeDispatchPermissionForAgent(
  requested: DispatchPresetPermissionMode,
  agent: Pick<DispatchAgentDescriptor, 'capabilities'> | null | undefined,
): DispatchPresetPermissionMode {
  const supported = supportedDispatchPermissionModes(agent);
  if (supported.includes(requested)) return requested;
  const agentDefault = agent?.capabilities?.defaultPermissionMode
    ? normalizePresetPermissionMode(agent.capabilities.defaultPermissionMode, supported[0] ?? 'auto_edit')
    : null;
  const preferred: Array<DispatchPresetPermissionMode | null> =
    requested === 'read_only'
      ? ['ask', 'auto_edit', agentDefault, 'full_access']
      : requested === 'ask'
        ? ['auto_edit', agentDefault, 'full_access', 'read_only']
        : requested === 'full_access'
          ? [agentDefault, 'auto_edit', 'ask', 'read_only']
          : [agentDefault, 'full_access', 'ask', 'read_only'];
  for (const candidate of preferred) {
    if (candidate && supported.includes(candidate)) return candidate;
  }
  return supported[0] ?? 'auto_edit';
}

function pickRecommendedPermission(agent: DispatchAgentDescriptor): DispatchPresetPermissionMode {
  return normalizeDispatchPermissionForAgent('auto_edit', agent);
}

/**
 * Dynamically synthesizes built-in recommended presets strictly from currently available agents
 * and their live model catalogs (never hardcoding stale model version numbers or unavailable agents).
 */
export function buildBuiltinDispatchPresets(
  agents: readonly DispatchAgentDescriptor[],
  modelsByAgent: Record<string, readonly DispatchModelOption[] | undefined>,
  labels?: {
    primaryModelFallback?: string;
    effortLabel?: (effort: string) => string;
  },
): DispatchPreset[] {
  const available = agents
    .filter((a) => !a.hidden && a.available)
    .sort((a, b) => {
      const ka = (a.adapter ?? a.id).toLowerCase();
      const kb = (b.adapter ?? b.id).toLowerCase();
      const ia = RECOMMENDED_AGENT_ORDER.indexOf(ka);
      const ib = RECOMMENDED_AGENT_ORDER.indexOf(kb);
      const ra = ia >= 0 ? ia : RECOMMENDED_AGENT_ORDER.length;
      const rb = ib >= 0 ? ib : RECOMMENDED_AGENT_ORDER.length;
      return ra - rb || a.label.localeCompare(b.label);
    });

  return available.map((agent) => {
    const models = modelsByAgent[agent.id] ?? [];
    const chosenModel = pickRecommendedModel(agent, models);
    const chosenEffort = pickRecommendedEffort(agent, chosenModel);
    const permissionMode = pickRecommendedPermission(agent);
    const modelText = chosenModel ? modelDisplayName(chosenModel) : (labels?.primaryModelFallback || '');
    const effortText = chosenEffort ? (labels?.effortLabel?.(chosenEffort) ?? chosenEffort) : '';
    const parts = [agent.label, modelText, effortText].filter(Boolean);
    return {
      id: builtinPresetId(agent.id),
      name: parts.join(' · '),
      agent: agent.id,
      model: chosenModel?.id ?? null,
      effort: chosenEffort,
      permissionMode,
      builtin: true,
    };
  });
}

export type DispatchPresetBadge = 'thread' | 'global' | 'custom' | 'builtin';

export interface OrderedDispatchPreset {
  preset: DispatchPreset;
  badges: DispatchPresetBadge[];
  rank: number;
}

/**
 * Orders presets strictly by:
 * 1. `[本会话]` (`threadDefaultPresetId`) — 1st, default selected
 * 2. `[全局]` (`globalDefaultPresetId`) — 2nd
 * 3. `[自定义]` (user custom presets)
 * 4. `[通用推荐]` (built-in recommendations)
 */
export function orderDispatchPresets(
  customPresets: readonly DispatchPreset[],
  builtinPresets: readonly DispatchPreset[],
  opts: {
    threadDefaultPresetId?: string | null;
    globalDefaultPresetId?: string | null;
    availableAgentIds?: ReadonlySet<string>;
  } = {},
): OrderedDispatchPreset[] {
  const all: DispatchPreset[] = [];
  const seen = new Set<string>();
  for (const preset of [...customPresets, ...builtinPresets]) {
    if (seen.has(preset.id)) continue;
    if (opts.availableAgentIds && opts.availableAgentIds.size > 0 && !opts.availableAgentIds.has(preset.agent)) {
      continue;
    }
    seen.add(preset.id);
    all.push(preset);
  }

  const ordered: OrderedDispatchPreset[] = all.map((preset) => {
    const isThread = Boolean(opts.threadDefaultPresetId && preset.id === opts.threadDefaultPresetId);
    const isGlobal = Boolean(opts.globalDefaultPresetId && preset.id === opts.globalDefaultPresetId);
    const badges: DispatchPresetBadge[] = [];
    if (isThread) badges.push('thread');
    if (isGlobal) badges.push('global');
    if (preset.builtin) badges.push('builtin');
    else badges.push('custom');

    const rank = isThread ? 0 : isGlobal ? 1 : preset.builtin ? 3 : 2;
    return { preset, badges, rank };
  });

  ordered.sort((a, b) => a.rank - b.rank);
  return ordered;
}

function resolvePersistedPresetById(
  settings: DispatchPresetSettings,
  presetId: string | null | undefined,
): DispatchPreset | null {
  if (!presetId) return null;
  const custom = settings.customPresets.find((p) => p.id === presetId);
  if (custom) return custom;
  const builtinAgent = parseBuiltinPresetAgentId(presetId);
  if (builtinAgent) {
    const snap = settings.builtinSnapshots?.[presetId];
    return {
      id: presetId,
      name: builtinAgent,
      agent: snap?.agent ?? builtinAgent,
      model: snap?.model ?? null,
      effort: snap?.effort ?? null,
      permissionMode: snap?.permissionMode ?? 'auto_edit',
      builtin: true,
    };
  }
  return null;
}

/**
 * Resolves the active persisted preset for daemon-side dispatch defaults:
 * `threadDefaults[parentThreadId]` -> `globalDefaultPresetId` -> null.
 */
export function resolvePersistedDispatchPreset(
  settings: DispatchPresetSettings,
  parentThreadId?: string | null,
): DispatchPreset | null {
  if (parentThreadId && settings.threadDefaults[parentThreadId]) {
    const threadPreset = resolvePersistedPresetById(settings, settings.threadDefaults[parentThreadId]);
    if (threadPreset) return threadPreset;
  }
  if (settings.globalDefaultPresetId) {
    const globalPreset = resolvePersistedPresetById(settings, settings.globalDefaultPresetId);
    if (globalPreset) return globalPreset;
  }
  return null;
}

/**
 * Determines whether the given thread (or global settings) already has a remembered
 * auto-dispatch default preset so writable `main-dispatch` requests without explicit `--agent`
 * can start directly without pausing on the inline Plan Card.
 */
export function hasRememberedAutoDispatchPreset(
  settings: DispatchPresetSettings,
  parentThreadId?: string | null,
): {
  autoDispatch: boolean;
  scope: 'thread' | 'global' | null;
  preset: DispatchPreset | null;
} {
  if (parentThreadId) {
    const threadPreset = resolvePersistedPresetById(settings, settings.threadDefaults[parentThreadId]);
    if (
      threadPreset &&
      (settings.autoDispatchByThread?.[parentThreadId] === true || settings.autoDispatchWithPreset === true)
    ) {
      return { autoDispatch: true, scope: 'thread', preset: threadPreset };
    }
  }
  const globalPreset = resolvePersistedPresetById(settings, settings.globalDefaultPresetId);
  if (globalPreset && settings.autoDispatchWithPreset === true) {
    return { autoDispatch: true, scope: 'global', preset: globalPreset };
  }
  return { autoDispatch: false, scope: null, preset: null };
}
