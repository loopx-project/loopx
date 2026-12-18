import { isValidLarkProfile } from './cli-runner.js';

/**
 * Pure TypeScript preflight detector for cross-stack single-App Feishu bot event-bus collisions.
 *
 * Feishu Open Platform WebSocket mode (`lark-cli event consume ... --as bot`) permits only one
 * active bot event-bus connection per Feishu App (`appId`). When Core `lark-bridge`, Workbench
 * `FeishuChat`, and Workbench `LarkEvents` (`im.message.receive_v1 --as bot`) share the same
 * Feishu App (either via explicit `appId` or via identical `lark-cli` profile), launching a
 * second bot consumer triggers `another event bus is already connected` (`busy-elsewhere`).
 *
 * Note: `--as user` event consumers (`task.*`, `vc.*`, `minutes.*`) and `--as user` read-only
 * polling never compete for the `--as bot` event bus and are never blocked by this guard.
 */

export type LarkBotEventOwner =
  | 'core-lark-bridge'
  | 'workbench-feishu-chat'
  | 'workbench-lark-channel';

export interface LarkBotEventPeer {
  owner: LarkBotEventOwner;
  /** Configured `lark-cli` profile name (`null` / `undefined` when using the global default profile). */
  profile?: string | null;
  /** Resolved Feishu Open Platform App ID, if known (never echoed in public-facing diagnostics). */
  appId?: string | null;
  /** Whether this peer currently owns or is actively connecting a `--as bot` event consumer. */
  active: boolean;
}

export interface LarkBotEventConflict {
  conflictingOwner: LarkBotEventOwner;
  eventKey: string;
  matchedBy: 'app_id' | 'profile';
  reasonCode: 'shared_bot_app_event_bus';
}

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

const OWNER_PRIORITY: Record<LarkBotEventOwner, number> = {
  'core-lark-bridge': 0,
  'workbench-feishu-chat': 1,
  'workbench-lark-channel': 2,
};

/**
 * Checks whether launching a `--as bot` event consumer for `selfOwner` would collide with an
 * active higher-priority (or already-running) peer sharing the same Feishu App ID or profile.
 */
export function detectBotEventBusConflict(params: {
  selfOwner: LarkBotEventOwner;
  eventKey: string;
  identity: 'bot' | 'user';
  profile?: string | null;
  appId?: string | null;
  peers: readonly LarkBotEventPeer[];
}): LarkBotEventConflict | null {
  if (params.identity !== 'bot') return null;

  const selfAppId = cleanAppId(params.appId);
  const selfProfile = cleanProfile(params.profile);

  const candidates = params.peers
    .filter((peer) => peer.active && peer.owner !== params.selfOwner)
    .sort((a, b) => OWNER_PRIORITY[a.owner] - OWNER_PRIORITY[b.owner]);

  for (const peer of candidates) {
    const peerAppId = cleanAppId(peer.appId);
    const peerProfile = cleanProfile(peer.profile);

    if (selfAppId && peerAppId) {
      if (selfAppId === peerAppId) {
        return {
          conflictingOwner: peer.owner,
          eventKey: params.eventKey,
          matchedBy: 'app_id',
          reasonCode: 'shared_bot_app_event_bus',
        };
      }
      // Distinct verified appIds never collide even if profile names look similar.
      continue;
    }

    if (selfProfile && peerProfile && selfProfile === peerProfile) {
      return {
        conflictingOwner: peer.owner,
        eventKey: params.eventKey,
        matchedBy: 'profile',
        reasonCode: 'shared_bot_app_event_bus',
      };
    }
  }

  return null;
}

const asRecord = (v: unknown): Record<string, any> =>
  v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, any>) : {};

const ACTIVE_BRIDGE_LISTENER_STATES = new Set(['listening', 'starting', 'retrying']);

/**
 * Discovers active `--as bot` event consumers managed by LoopX Core `lark-bridge` over Core's
 * loopback APIs (`/api/chat/lark/private-conversations`, `/api/chat/lark/connections`, and
 * `/api/chat/lark/apps?verify=false`). Fails open to `[]` if Core is offline or unreachable.
 */
export async function readCoreLarkBridgeBotPeers(
  coreEndpoint: string | URL | null | undefined,
  options: { fetchImpl?: typeof fetch; timeoutMs?: number } = {},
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
  const appsRaw = Array.isArray(appsSnap?.apps) ? appsSnap.apps : [];
  for (const raw of appsRaw) {
    const row = asRecord(raw);
    const ref = cleanProfile(typeof row.app_ref === 'string' ? row.app_ref : typeof row.appRef === 'string' ? row.appRef : null);
    const appId = cleanAppId(typeof row.app_id === 'string' ? row.app_id : typeof row.appId === 'string' ? row.appId : null);
    if (ref && appId) appIdByRef.set(ref, appId);
  }

  const activeByKey = new Map<string, LarkBotEventPeer>();
  const recordActive = (profileRaw: unknown, appIdRaw: unknown) => {
    const profile = cleanProfile(typeof profileRaw === 'string' ? profileRaw : null);
    const explicitAppId = cleanAppId(typeof appIdRaw === 'string' ? appIdRaw : null);
    const appId = explicitAppId ?? (profile ? appIdByRef.get(profile) ?? null : null);
    if (!profile && !appId) return;
    const key = `${appId ?? ''}:${profile ?? ''}`;
    activeByKey.set(key, {
      owner: 'core-lark-bridge',
      profile,
      appId,
      active: true,
    });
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

  return [...activeByKey.values()];
}
