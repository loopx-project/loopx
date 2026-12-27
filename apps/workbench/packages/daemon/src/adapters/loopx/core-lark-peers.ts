import {
  isValidLarkProfile,
  probeLarkAuthStatus,
  type LarkBotEventPeer,
  type LarkProcessOptions,
} from '@loopx/lark';

const asRecord = (v: unknown): Record<string, any> =>
  v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, any>) : {};

function cleanProfile(profile?: string | null): string | null {
  if (!profile) return null;
  const trimmed = profile.trim();
  return trimmed && isValidLarkProfile(trimmed) ? trimmed : null;
}

function cleanAppId(appId?: string | null): string | null {
  if (!appId) return null;
  const trimmed = appId.trim();
  return trimmed ? trimmed : null;
}

const ACTIVE_BRIDGE_LISTENER_STATES = new Set(['listening', 'starting', 'retrying']);
const APP_ID_POSITIVE_TTL_MS = 60_000;
const APP_ID_NEGATIVE_TTL_MS = 10_000;
const APP_ID_CACHE_MAX_ENTRIES = 64;

interface CachedProfileAppId {
  appId: string | null;
  expiresAt: number;
}

const coreProfileAppIdCache = new Map<string, CachedProfileAppId>();

export function clearCoreLarkBridgeAppIdCache(): void {
  coreProfileAppIdCache.clear();
}

async function resolveCachedProfileAppId(
  profile: string,
  options: LarkProcessOptions & { cliTimeoutMs?: number },
): Promise<string | null> {
  const cacheKey = `${options.executable ?? ''}::${profile}`;
  const now = Date.now();
  const cached = coreProfileAppIdCache.get(cacheKey);
  if (cached && cached.expiresAt > now) {
    return cached.appId;
  }
  const probe = await probeLarkAuthStatus({
    profile,
    executable: options.executable,
    env: options.env,
    timeoutMs: options.cliTimeoutMs ?? 2_000,
  });
  const appId = cleanAppId(probe.appId);
  if (coreProfileAppIdCache.size >= APP_ID_CACHE_MAX_ENTRIES) {
    const oldest = coreProfileAppIdCache.keys().next().value;
    if (oldest !== undefined) coreProfileAppIdCache.delete(oldest);
  }
  coreProfileAppIdCache.set(cacheKey, {
    appId,
    expiresAt: now + (appId ? APP_ID_POSITIVE_TTL_MS : APP_ID_NEGATIVE_TTL_MS),
  });
  return appId;
}

export interface ReadCoreLarkBridgeBotPeersOptions extends LarkProcessOptions {
  fetchImpl?: typeof fetch;
  timeoutMs?: number;
  cliTimeoutMs?: number;
  /**
   * Optional local `lark-cli --profile <ref> auth status` resolver (or `false` to skip local CLI
   * resolution). LoopX Core HTTP endpoints (`/api/chat/lark/apps`, `/api/chat/lark/private-conversations`,
   * `/api/chat/lark/connections`) intentionally omit raw `app_id`, so resolving active `app_ref`
   * profiles locally on the daemon host enables cross-profile single-App collision detection
   * without exposing `appId` over HTTP.
   */
  resolveProfileAppId?: ((profile: string) => Promise<string | null> | string | null) | false;
}

/**
 * Workbench Core-adapter reader discovering active `--as bot` event consumers managed by LoopX Core
 * `lark-bridge` over Core's loopback APIs (`/api/chat/lark/private-conversations`,
 * `/api/chat/lark/connections`, and `/api/chat/lark/apps?verify=false`).
 * Fails open to `[]` if Core is offline or unreachable.
 */
export async function readCoreLarkBridgeBotPeers(
  coreEndpoint: string | URL | null | undefined,
  options: ReadCoreLarkBridgeBotPeersOptions = {},
): Promise<LarkBotEventPeer[]> {
  if (!coreEndpoint) return [];
  const fetchFn = options.fetchImpl ?? globalThis.fetch;
  if (typeof fetchFn !== 'function') return [];

  const base = String(coreEndpoint).replace(/\/+$/, '');
  const timeoutMs = options.timeoutMs ?? 2_500;

  const getJson = async (path: string): Promise<Record<string, any> | null> => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    timer.unref?.();
    try {
      const res = await fetchFn(`${base}${path}`, {
        method: 'GET',
        headers: { accept: 'application/json' },
        signal: controller.signal,
      });
      if (!res.ok) return null;
      return asRecord(await res.json());
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
    }
  };

  const [privateSnap, goalSnap, appsSnap] = await Promise.all([
    getJson('/api/chat/lark/private-conversations?verify=false'),
    getJson('/api/chat/lark/connections?verify=false'),
    getJson('/api/chat/lark/apps?verify=false'),
  ]);

  const appIdByRef = new Map<string, string>();
  const defaultProfiles = new Set<string>();
  const appsRaw = Array.isArray(appsSnap?.apps) ? appsSnap.apps : [];
  for (const raw of appsRaw) {
    const row = asRecord(raw);
    const ref = cleanProfile(
      typeof row.app_ref === 'string' ? row.app_ref : typeof row.appRef === 'string' ? row.appRef : null,
    );
    const appId = cleanAppId(
      typeof row.app_id === 'string' ? row.app_id : typeof row.appId === 'string' ? row.appId : null,
    );
    if (ref && appId) appIdByRef.set(ref, appId);
    if (ref && row.active === true) defaultProfiles.add(ref);
  }

  const pendingPeers: Array<{ profile: string | null; appId: string | null; isDefaultProfile: boolean }> = [];
  const seenCandidates = new Set<string>();
  const recordActive = (profileRaw: unknown, appIdRaw: unknown) => {
    const profile = cleanProfile(typeof profileRaw === 'string' ? profileRaw : null);
    const explicitAppId = cleanAppId(typeof appIdRaw === 'string' ? appIdRaw : null);
    const appId = explicitAppId ?? (profile ? appIdByRef.get(profile) ?? null : null);
    if (!profile && !appId) return;
    const isDefaultProfile = Boolean(profile && defaultProfiles.has(profile));
    const dedupKey = `${appId ?? ''}:${profile ?? ''}`;
    if (seenCandidates.has(dedupKey)) return;
    seenCandidates.add(dedupKey);
    pendingPeers.push({ profile, appId, isDefaultProfile });
  };

  const privateRows = Array.isArray(privateSnap?.connections)
    ? privateSnap.connections
    : Array.isArray(privateSnap?.bindings)
      ? privateSnap.bindings
      : [];
  for (const raw of privateRows) {
    const row = asRecord(raw);
    if (row.enabled === false) continue;
    const status = String(row.listener_status ?? row.listenerStatus ?? '').toLowerCase();
    if (status && !ACTIVE_BRIDGE_LISTENER_STATES.has(status)) continue;
    recordActive(row.app_ref ?? row.appRef ?? row.profile, row.app_id ?? row.appId);
  }

  const goalRows = Array.isArray(goalSnap?.connections) ? goalSnap.connections : [];
  for (const raw of goalRows) {
    const row = asRecord(raw);
    if (row.enabled === false) continue;
    const status = String(row.listener_status ?? row.listenerStatus ?? '').toLowerCase();
    if (status && !ACTIVE_BRIDGE_LISTENER_STATES.has(status)) continue;
    recordActive(row.app_ref ?? row.appRef ?? row.profile, row.app_id ?? row.appId);
  }

  const resolver =
    options.resolveProfileAppId === false
      ? null
      : options.resolveProfileAppId ?? ((profile: string) => resolveCachedProfileAppId(profile, options));

  const resolvedByProfile = new Map<string, string | null>();
  if (resolver) {
    const missingProfiles = [...new Set(pendingPeers.filter((p) => !p.appId && p.profile).map((p) => p.profile!))];
    await Promise.all(
      missingProfiles.map(async (profile) => {
        try {
          resolvedByProfile.set(profile, cleanAppId(await resolver(profile)));
        } catch {
          resolvedByProfile.set(profile, null);
        }
      }),
    );
  }

  const activeByKey = new Map<string, LarkBotEventPeer>();
  for (const peer of pendingPeers) {
    const appId = peer.appId ?? (peer.profile ? resolvedByProfile.get(peer.profile) ?? null : null);
    const key = `${appId ?? ''}:${peer.profile ?? ''}`;
    activeByKey.set(key, {
      owner: 'core-lark-bridge',
      profile: peer.profile,
      appId,
      ...(peer.isDefaultProfile ? { isDefaultProfile: true } : {}),
      active: true,
    });
  }

  return [...activeByKey.values()];
}
