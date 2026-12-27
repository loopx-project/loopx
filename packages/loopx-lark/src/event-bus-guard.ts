import { isValidLarkProfile } from "./cli-runner.ts";
import type { BotEventBusBlockingOwner } from "./event-bus-lease.ts";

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
  selfOwner?: LarkBotEventOwner,
): LarkBotEventConflict {
  let conflictingOwner: LarkBotEventOwner = "core-lark-bridge";
  if (blockingOwner) {
    if (blockingOwner.owner_stack === "loopx-core") conflictingOwner = "core-lark-bridge";
    else if (blockingOwner.holder_id === "workbench-lark-channel") conflictingOwner = "workbench-lark-channel";
    else if (blockingOwner.holder_id === "workbench-feishu-chat") conflictingOwner = "workbench-feishu-chat";
    else if (selfOwner === "workbench-feishu-chat") conflictingOwner = "core-lark-bridge";
  }
  return {
    conflictingOwner,
    eventKey,
    matchedBy: "app_id",
    reasonCode: "shared_bot_app_event_bus",
  };
}
