/**
 * Canonical Lark (Feishu) project-bot API scope bundle and console apply-URL builder.
 * Migrated from Python `loopx/extensions/lark/bot_scopes.py` as the single source of truth.
 */

import { LARK_APP_ID_RE } from "./identities.ts";

export const OFFICIAL_SCOPE_APPLY_HOSTS = ["open.feishu.cn", "open.larkoffice.com"] as const;

export const CORE_BOT_SCOPES = [
  "im:message",
  "im:chat:read",
  "im:chat:create",
  "im:chat:update",
  "im:chat.members:read",
  "im:chat.members:write_only",
  "contact:user.base:readonly",
  "contact:contact.base:readonly",
  "application:application:self_manage",
  "application:bot.basic_info:read",
] as const;

export const INBOX_BOT_SCOPES = [
  "im:message:readonly",
  "im:message.group_msg",
  "im:message.group_msg.include_bot:read",
  "im:message.p2p_msg:readonly",
] as const;

export const SINK_BOT_SCOPES = [
  "cardkit:card:read",
  "cardkit:card:write",
  "docs:document.comment:read",
  "docs:document.comment:create",
  "docs:document.comment:delete",
] as const;

export const RECOMMENDED_BOT_SCOPES = [
  ...CORE_BOT_SCOPES,
  ...INBOX_BOT_SCOPES,
  ...SINK_BOT_SCOPES,
] as const;

function pythonUrlQuote(value: string): string {
  // Match Python urllib.parse.quote(value, safe="/")
  return encodeURIComponent(value).replace(/%2F/gi, "/");
}

export function recommendedBotScopeApplyUrl(
  appId: string,
  host = "open.larkoffice.com",
): string {
  const normalizedAppId = String(appId ?? "");
  if (!LARK_APP_ID_RE.test(normalizedAppId)) {
    const err = new Error("app id must begin with cli_");
    err.name = "ValueError";
    throw err;
  }
  if (!(OFFICIAL_SCOPE_APPLY_HOSTS as readonly string[]).includes(host)) {
    const err = new Error("unsupported scope-apply host");
    err.name = "ValueError";
    throw err;
  }
  const scopes = RECOMMENDED_BOT_SCOPES.join(",");
  return `https://${host}/page/scope-apply?clientID=${pythonUrlQuote(normalizedAppId)}&scopes=${pythonUrlQuote(scopes)}`;
}

export function botScopesRpcDispatch(payload: Record<string, unknown>): unknown {
  const op = String(payload.op ?? "");
  switch (op) {
    case "bundles":
      return {
        core: [...CORE_BOT_SCOPES],
        inbox: [...INBOX_BOT_SCOPES],
        sink: [...SINK_BOT_SCOPES],
        recommended: [...RECOMMENDED_BOT_SCOPES],
      };
    case "apply_url":
      return recommendedBotScopeApplyUrl(
        String(payload.appId ?? ""),
        typeof payload.host === "string" ? payload.host : "open.larkoffice.com",
      );
    default: {
      const err = new Error(`unsupported bot_scopes operation: ${op}`);
      err.name = "ValueError";
      throw err;
    }
  }
}
