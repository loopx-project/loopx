/**
 * Canonical settings route resolver with 100% backward compatibility for legacy
 * notification and Feishu/Lark settings paths.
 *
 * Legacy entries consolidated into two orthogonal first-level pages:
 * - `notifications` (`push`, `loopx-notify` -> section focus)
 * - `feishu-integrations` (`loopx-lark-bridge`, `feishu`, `assistant/lark` -> section/subview)
 */

export type NotificationsSectionId = 'browser' | 'steward' | 'goals' | 'push';
export type FeishuIntegrationsSectionId = 'bridge' | 'bot' | 'signals';
export type SettingsSectionFocusId = NotificationsSectionId | FeishuIntegrationsSectionId;

export interface ResolvedSettingsRoute {
  /** Top-level entry ID in `settingsGroups` (e.g. 'notifications', 'feishu-integrations', 'general'). */
  entryId: string;
  /** Canonical path stored in settingsPath / URL hash (preserves sub-paths when meaningful). */
  canonicalPath: string;
  /** Optional in-page section to scroll into view and highlight. */
  focusSection: SettingsSectionFocusId | null;
  /** Optional nested sub-page rendered inside the entry (e.g. 'assistant-lark'). */
  subview: 'assistant-lark' | null;
  /** True when the input matched a legacy route alias (`push`, `loopx-notify`, `loopx-lark-bridge`, `feishu`). */
  isLegacyAlias: boolean;
}

const NOTIFICATIONS_SECTIONS = new Set<NotificationsSectionId>(['browser', 'steward', 'goals', 'push']);
const FEISHU_SECTIONS = new Set<FeishuIntegrationsSectionId>(['bridge', 'bot', 'signals']);

export function resolveSettingsRoute(rawPath: string): ResolvedSettingsRoute {
  const cleaned = rawPath.replace(/^\/+|\/+$/g, '');
  if (!cleaned) {
    return { entryId: '', canonicalPath: '', focusSection: null, subview: null, isLegacyAlias: false };
  }
  const [head, ...rest] = cleaned.split('/');
  const tail = rest.join('/');

  // Legacy notification paths
  if (head === 'push') {
    return {
      entryId: 'notifications',
      canonicalPath: 'notifications/push',
      focusSection: 'push',
      subview: null,
      isLegacyAlias: true,
    };
  }
  if (head === 'loopx-notify') {
    return {
      entryId: 'notifications',
      canonicalPath: 'notifications/goals',
      focusSection: 'goals',
      subview: null,
      isLegacyAlias: true,
    };
  }

  // Canonical notifications paths
  if (head === 'notifications') {
    const focus = NOTIFICATIONS_SECTIONS.has(tail as NotificationsSectionId)
      ? (tail as NotificationsSectionId)
      : null;
    return {
      entryId: 'notifications',
      canonicalPath: focus ? `notifications/${focus}` : 'notifications',
      focusSection: focus,
      subview: null,
      isLegacyAlias: false,
    };
  }

  // Legacy Feishu integration paths
  if (head === 'loopx-lark-bridge') {
    return {
      entryId: 'feishu-integrations',
      canonicalPath: 'feishu-integrations/bridge',
      focusSection: 'bridge',
      subview: null,
      isLegacyAlias: true,
    };
  }
  if (head === 'feishu') {
    return {
      entryId: 'feishu-integrations',
      canonicalPath: 'feishu-integrations/bot',
      focusSection: 'bot',
      subview: null,
      isLegacyAlias: true,
    };
  }

  // Personal Lark signal capture direct route (`assistant/lark`)
  if (head === 'assistant' && tail === 'lark') {
    return {
      entryId: 'feishu-integrations',
      canonicalPath: 'assistant/lark',
      focusSection: 'signals',
      subview: 'assistant-lark',
      isLegacyAlias: false,
    };
  }

  // Canonical Feishu integrations paths
  if (head === 'feishu-integrations') {
    if (tail === 'assistant/lark') {
      return {
        entryId: 'feishu-integrations',
        canonicalPath: 'assistant/lark',
        focusSection: 'signals',
        subview: 'assistant-lark',
        isLegacyAlias: false,
      };
    }
    const focus = FEISHU_SECTIONS.has(tail as FeishuIntegrationsSectionId)
      ? (tail as FeishuIntegrationsSectionId)
      : null;
    return {
      entryId: 'feishu-integrations',
      canonicalPath: focus ? `feishu-integrations/${focus}` : 'feishu-integrations',
      focusSection: focus,
      subview: null,
      isLegacyAlias: false,
    };
  }

  return {
    entryId: head,
    canonicalPath: cleaned,
    focusSection: null,
    subview: null,
    isLegacyAlias: false,
  };
}

/**
 * Compute the parent path for Back navigation inside Settings.
 * - True sub-pages (`assistant/lark`, `quota/<id>`) return to their parent settings entry.
 * - In-page section focus anchors (`notifications/push`, `feishu-integrations/bridge`, etc.)
 *   behave as top-level detail views (`null` -> index on mobile, close on desktop).
 */
export function resolveSettingsParentPath(rawPath: string): string | null {
  const cleaned = rawPath.replace(/^\/+|\/+$/g, '');
  if (!cleaned) return null;
  const resolved = resolveSettingsRoute(cleaned);
  if (resolved.subview === 'assistant-lark') {
    return 'feishu-integrations';
  }
  if (resolved.entryId === 'notifications' || resolved.entryId === 'feishu-integrations') {
    return null;
  }
  if (cleaned.includes('/')) {
    return cleaned.slice(0, cleaned.lastIndexOf('/'));
  }
  return null;
}
