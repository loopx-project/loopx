import { isValidLarkProfile } from "./cli-runner.ts";
import type { LarkEventConsumeSupervisorOptions } from "./event-consume-supervisor.ts";
import { defaultBotEventBusLeaseDir, type BotEventBusBlockingOwner } from "./event-bus-lease.ts";

export type LarkBotEventOwner =
  | "core-lark-bridge"
  | "workbench-feishu-chat"
  | "workbench-lark-channel";

export interface LarkBotEventPeer {
  owner: LarkBotEventOwner;
  profile?: string | null;
  appId?: string | null;
  isDefaultProfile?: boolean;
  active: boolean;
}

export interface LarkBotEventConflict {
  conflictingOwner: LarkBotEventOwner;
  eventKey: string;
  matchedBy: "app_id" | "profile";
  reasonCode: "shared_bot_app_event_bus";
}

const cleanProfile = (profile?: string | null): string | null => {
  const trimmed = profile?.trim() ?? "";
  return trimmed && isValidLarkProfile(trimmed) ? trimmed : null;
};

const cleanAppId = (appId?: string | null): string | null => {
  const trimmed = appId?.trim() ?? "";
  return trimmed ? trimmed : null;
};

const OWNER_PRIORITY: Record<LarkBotEventOwner, number> = {
  "core-lark-bridge": 0,
  "workbench-feishu-chat": 1,
  "workbench-lark-channel": 2,
};

export function detectBotEventBusConflict(params: {
  selfOwner: LarkBotEventOwner;
  eventKey: string;
  identity: "bot" | "user";
  profile?: string | null;
  appId?: string | null;
  isDefaultProfile?: boolean;
  peers: readonly LarkBotEventPeer[];
}): LarkBotEventConflict | null {
  if (params.identity !== "bot") return null;
  const selfAppId = cleanAppId(params.appId);
  const selfProfile = cleanProfile(params.profile);
  const selfUsesDefault = selfProfile === null || params.isDefaultProfile === true;

  const candidates = params.peers
    .filter((peer) => peer.active && peer.owner !== params.selfOwner)
    .sort((a, b) => OWNER_PRIORITY[a.owner] - OWNER_PRIORITY[b.owner]);

  for (const peer of candidates) {
    const peerAppId = cleanAppId(peer.appId);
    const peerProfile = cleanProfile(peer.profile);
    const peerUsesDefault = peerProfile === null || peer.isDefaultProfile === true;
    if (selfAppId && peerAppId) {
      if (selfAppId === peerAppId) {
        return {
          conflictingOwner: peer.owner,
          eventKey: params.eventKey,
          matchedBy: "app_id",
          reasonCode: "shared_bot_app_event_bus",
        };
      }
      continue;
    }
    if ((selfProfile && peerProfile && selfProfile === peerProfile) || (selfUsesDefault && peerUsesDefault)) {
      return {
        conflictingOwner: peer.owner,
        eventKey: params.eventKey,
        matchedBy: "profile",
        reasonCode: "shared_bot_app_event_bus",
      };
    }
  }
  return null;
}

export function leaseBlockingOwnerToBotConflict(
  blockingOwner: BotEventBusBlockingOwner | null,
  eventKey: string,
): LarkBotEventConflict {
  let conflictingOwner: LarkBotEventOwner = "core-lark-bridge";
  if (blockingOwner) {
    if (blockingOwner.owner_stack === "loopx-core") conflictingOwner = "core-lark-bridge";
    else if (blockingOwner.holder_id === "workbench-lark-channel") conflictingOwner = "workbench-lark-channel";
    else if (blockingOwner.holder_id === "workbench-feishu-chat") conflictingOwner = "workbench-feishu-chat";
  }
  return {
    conflictingOwner,
    eventKey,
    matchedBy: "app_id",
    reasonCode: "shared_bot_app_event_bus",
  };
}

// Profile discovery is advisory. The supervisor must still acquire the machine
// lease for the observed App, even when peer discovery is offline or races.
export function workbenchBotConsumer(options: {
  owner: Exclude<LarkBotEventOwner, "core-lark-bridge">;
  eventKey: string;
  profile?: string;
  env?: NodeJS.ProcessEnv;
  leaseDir?: string;
  prepare: () => Promise<{ ready: boolean; appId: string | null }>;
  peers?: () => Promise<LarkBotEventPeer[]> | LarkBotEventPeer[];
  onConflict: (conflict: LarkBotEventConflict | null) => void;
}): Pick<LarkEventConsumeSupervisorOptions, "beforeConnect" | "lease" | "eventKey" | "identity" | "profile" | "env"> {
  const { owner, eventKey, profile, onConflict } = options;
  return {
    identity: "bot", eventKey, profile, env: options.env,
    async beforeConnect(isCurrent) {
      const [identity, peers] = await Promise.all([
        options.prepare(),
        Promise.resolve().then(() => options.peers?.() ?? []).catch(() => []),
      ]);
      if (!isCurrent()) return { proceed: false, retry: false };
      const conflict = detectBotEventBusConflict({
        selfOwner: owner, eventKey, identity: "bot", profile, appId: identity.appId, peers,
      });
      onConflict(conflict);
      if (conflict) return { proceed: false, status: "busy-elsewhere" };
      return { proceed: identity.ready, botAppId: identity.appId };
    },
    lease: {
      leaseDir: options.leaseDir ?? defaultBotEventBusLeaseDir(options.env),
      ownerStack: "workbench-daemon",
      holderId: owner,
      onLeaseConflict: ({ blocking_owner }) => onConflict(leaseBlockingOwnerToBotConflict(blocking_owner, eventKey)),
    },
  };
}
