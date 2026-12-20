import type {
  FeishuQuickTriggers,
  FeishuSettings,
  FeishuStatus,
  FeishuTopicChat,
  LarkChannelSettings,
  LarkChannelStatus,
  LarkDiagnosticSurface,
  LarkDiagnostics,
  PushSettings,
} from './api';
import type { LarkBridgeSnapshot } from './loopx/lark-bridge';

/** Stable role ids used by the page's `data-settings-group` anchors. */
export type LarkRoleId = 'bridge' | 'bot' | 'signals';
export type LarkSurfaceId = LarkRoleId | 'push' | (string & {});

export interface UnifiedLarkInput {
  bridge?: LarkBridgeSnapshot | null;
  bridgeSnapshot?: LarkBridgeSnapshot | null;
  feishuStatus?: FeishuStatus | null;
  feishuSettings?: FeishuSettings | null;
  pushSettings?: PushSettings | null;
  larkSettings?: LarkChannelSettings | null;
  /** Alias used by callers that name the personal channel explicitly. */
  larkChannel?: LarkChannelSettings | null;
  larkStatus?: LarkChannelStatus | null;
  diagnostics?: LarkDiagnostics | null;
}

export type LarkFindingCode = 'same-app-conflict' | 'busy-elsewhere' | 'unpinned-profile';

export interface UnifiedLarkFinding {
  id: string;
  code: LarkFindingCode;
  kind: 'event-bus' | 'profile';
  severity: 'warning';
  /** Canonical surface ids: bridge, bot, signals, push, or a daemon-provided owner. */
  surfaces: string[];
  /** Raw owner ids when the daemon distinguishes several components inside one surface. */
  owners: string[];
  profile?: string;
  appId?: string;
  matchedBy?: 'appId' | 'profile' | 'explicit';
}

export interface LarkRoleSummary {
  id: LarkRoleId;
  responsibility: 'managed-steward-groups' | 'local-threads-quick-triggers-topic-groups' | 'read-only-user-signals';
  enabled: boolean;
  configured: boolean;
  active: boolean;
  warning: boolean;
  profile: string | null;
  quickTriggerCount: number;
  quickTriggersEnabled: boolean;
  topicChatCount: number;
}

export interface UnifiedLarkStatus {
  findings: UnifiedLarkFinding[];
  /** Same-App conflicts and busy event buses. */
  conflicts: UnifiedLarkFinding[];
  /** Unpinned inherited-profile warnings. */
  warnings: UnifiedLarkFinding[];
  busyElsewhere: boolean;
  showHealthStrip: boolean;
  roles: LarkRoleSummary[];
  summary: Record<LarkRoleId, LarkRoleSummary> & {
    core: LarkRoleSummary;
    workbench: LarkRoleSummary;
    personal: LarkRoleSummary;
  };
}

interface EventConsumer {
  ownerId: string;
  surface: string;
  profile: string;
  /** False when a diagnostics record omitted profile entirely; do not equate unknown with default. */
  profileKnown: boolean;
  appId: string;
  active: boolean;
  busy: boolean;
}

const SURFACE_ALIASES: Record<string, string> = {
  core: 'bridge',
  'core-bridge': 'bridge',
  'core-lark-bridge': 'bridge',
  'lark-bridge': 'bridge',
  bridge: 'bridge',
  'core-private': 'bridge',
  'core-private-bridge': 'bridge',
  'core-goal': 'bridge',
  'core-goal-channel': 'bridge',
  'core-goal-topic': 'bridge',
  'workbench-bridge': 'bridge',
  feishu: 'bot',
  'feishu-chat': 'bot',
  'workbench-feishu': 'bot',
  'workbench-feishu-chat': 'bot',
  'workbench-bot': 'bot',
  bot: 'bot',
  'lark-events': 'signals',
  'lark-channel': 'signals',
  'personal-signals': 'signals',
  signals: 'signals',
  connector: 'signals',
  'workbench-lark': 'signals',
  'workbench-lark-events': 'signals',
  push: 'push',
  'push-service': 'push',
  'workbench-push': 'push',
};

const SURFACE_RANK: Record<string, number> = { bridge: 0, bot: 1, signals: 2, push: 3 };
const FINDING_RANK: Record<LarkFindingCode, number> = { 'same-app-conflict': 0, 'busy-elsewhere': 1, 'unpinned-profile': 2 };
const CORE_ACTIVE = new Set(['listening', 'starting', 'retrying']);
const BUSY_STATES = new Set(['busy-elsewhere', 'bus-conflict', 'conflict']);
const LIVE_STATES = new Set(['live', 'listening', 'connecting', 'starting', 'retrying', 'active']);

export function canonicalLarkSurface(raw: string | null | undefined): string {
  const key = (raw ?? '').trim().toLowerCase();
  if (!key) return 'diagnostic';
  if (key.startsWith('core:') || key.startsWith('bridge:')) return 'bridge';
  if (key.startsWith('signals:')) return 'signals';
  return SURFACE_ALIASES[key] ?? key;
}

function text(value: unknown): string {
  if (typeof value === 'string') return value.trim();
  if (typeof value === 'number' && Number.isFinite(value)) return String(value);
  return '';
}

function firstText(record: Record<string, unknown>, keys: readonly string[]): string {
  for (const key of keys) {
    const value = text(record[key]);
    if (value) return value;
  }
  return '';
}

function firstBool(record: Record<string, unknown>, keys: readonly string[]): boolean | undefined {
  for (const key of keys) {
    const value = record[key];
    if (typeof value === 'boolean') return value;
  }
  return undefined;
}

function firstArray(record: Record<string, unknown>, keys: readonly string[]): unknown[] {
  for (const key of keys) {
    const value = record[key];
    if (Array.isArray(value)) return value;
  }
  return [];
}

function compareKey(value: string): string {
  return value.trim().toLowerCase();
}

function bySurfaceRank(a: string, b: string): number {
  return (SURFACE_RANK[a] ?? 99) - (SURFACE_RANK[b] ?? 99) || a.localeCompare(b);
}

function sortedSurfaces(values: Iterable<string>): string[] {
  return [...new Set(values)].sort(bySurfaceRank);
}

function roleSummary(id: LarkRoleId): LarkRoleSummary {
  return {
    id,
    responsibility: id === 'bridge'
      ? 'managed-steward-groups'
      : id === 'bot' ? 'local-threads-quick-triggers-topic-groups' : 'read-only-user-signals',
    enabled: false,
    configured: false,
    active: false,
    warning: false,
    profile: null,
    quickTriggerCount: 0,
    quickTriggersEnabled: false,
    topicChatCount: 0,
  };
}

/** Empty means "inherit the CLI's current default", which can silently change identity. */
export function normalizeLarkProfile(value: string | null | undefined): string {
  return (value ?? '').trim();
}

/** Comparison key shared by settings (`''`) and Track 2 diagnostics (`'default'`). */
export function larkProfileKey(value: string | null | undefined): string {
  const profile = normalizeLarkProfile(value);
  return profile.toLowerCase() === 'default' ? '' : profile.toLowerCase();
}

export function isUnpinnedLarkProfile(value: string | null | undefined): boolean {
  return larkProfileKey(value) === '';
}

/** Two known profiles collide when both name the same explicit profile or both inherit default. */
function sameLarkProfile(a: EventConsumer, b: EventConsumer): boolean {
  if (!a.profileKnown || !b.profileKnown) return false;
  return larkProfileKey(a.profile) === larkProfileKey(b.profile);
}

const LARK_PROFILE_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$/;

/** Empty is valid (inherit); otherwise the daemon's explicit profile grammar applies. */
export function isValidLarkProfile(value: string | null | undefined): boolean {
  const profile = normalizeLarkProfile(value);
  return profile === '' || LARK_PROFILE_RE.test(profile);
}

// Code points keep the source free of locale prose; these are the daemon's starter phrases.
export const DEFAULT_QUICK_TRIGGER_PHRASES: readonly string[] = [
  String.fromCodePoint(0x6211, 0x770b, 0x770b),
  String.fromCodePoint(0x70bc, 0x5316, 0x4e00, 0x4e0b),
];
export const MAX_QUICK_TRIGGER_PHRASES = 20;
export const MAX_QUICK_TRIGGER_PHRASE_LEN = 64;
export const MAX_TOPIC_CHATS = 50;

export function normalizeQuickTriggers(value: FeishuQuickTriggers | null | undefined): { enabled: boolean; phrases: string[] } {
  if (!value || typeof value !== 'object') return { enabled: false, phrases: [] };
  const phrases: string[] = [];
  const seen = new Set<string>();
  for (const raw of Array.isArray(value.phrases) ? value.phrases : []) {
    if (typeof raw !== 'string') continue;
    const phrase = raw.trim();
    const key = phrase.toLowerCase();
    if (!phrase || phrase.length > MAX_QUICK_TRIGGER_PHRASE_LEN || seen.has(key)) continue;
    seen.add(key);
    phrases.push(phrase);
  }
  return { enabled: value.enabled === true, phrases };
}

/** Turning the feature on offers the two starter phrases; an existing list is never replaced. */
export function withQuickTriggersEnabled(
  value: FeishuQuickTriggers | null | undefined,
  enabled: boolean,
): { enabled: boolean; phrases: string[] } {
  const current = normalizeQuickTriggers(value);
  if (enabled && current.phrases.length === 0) return { enabled, phrases: [...DEFAULT_QUICK_TRIGGER_PHRASES] };
  return { ...current, enabled };
}

export type QuickTriggerPhraseIssue = 'empty' | 'too-long' | 'duplicate' | 'limit' | null;

export function quickTriggerPhraseIssue(phrases: readonly string[], raw: string): QuickTriggerPhraseIssue {
  const phrase = raw.trim();
  if (!phrase) return 'empty';
  if (phrase.length > MAX_QUICK_TRIGGER_PHRASE_LEN) return 'too-long';
  if (phrases.some(item => item.toLowerCase() === phrase.toLowerCase())) return 'duplicate';
  if (phrases.length >= MAX_QUICK_TRIGGER_PHRASES) return 'limit';
  return null;
}

export function addQuickTriggerPhrase(phrases: readonly string[], raw: string): string[] | null {
  if (quickTriggerPhraseIssue(phrases, raw)) return null;
  return [...phrases, raw.trim()];
}

export function removeQuickTriggerPhrase(phrases: readonly string[], phrase: string): string[] {
  return phrases.filter(item => item !== phrase);
}

export type TopicChatIssue = 'empty' | 'invalid-chat-id' | 'duplicate' | 'limit' | 'name-too-long' | null;

/** The daemon accepts printable non-ASCII-free chat ids up to 100 chars and no whitespace. */
export function isValidTopicChatId(raw: string): boolean {
  const chatId = raw.trim();
  return /^[\x21-\x7e]{1,100}$/.test(chatId);
}

export function topicChatIssue(chats: readonly FeishuTopicChat[], chatId: string, name = ''): TopicChatIssue {
  const id = chatId.trim();
  if (!id) return 'empty';
  if (!isValidTopicChatId(id)) return 'invalid-chat-id';
  if (chats.some(chat => chat.chatId === id)) return 'duplicate';
  if (chats.length >= MAX_TOPIC_CHATS) return 'limit';
  if (name.trim().length > 100) return 'name-too-long';
  return null;
}

export function addTopicChat(
  chats: readonly FeishuTopicChat[],
  input: { chatId: string; name?: string; requireMention?: boolean },
): FeishuTopicChat[] | null {
  const chatId = input.chatId.trim();
  const name = input.name?.trim() ?? '';
  if (topicChatIssue(chats, chatId, name)) return null;
  return [...chats, {
    chatId,
    ...(name ? { name } : {}),
    requireMention: input.requireMention === true,
  }];
}

function readDiagnosticRecord(raw: LarkDiagnosticSurface, source: 'surface' | 'lease'): EventConsumer | null {
  const record = raw as Record<string, unknown>;
  const owner = firstText(record, ['surface', 'owner', 'id', 'component']) || 'diagnostic';
  const identity = firstText(record, ['identityMode', 'identity_mode', 'identity', 'mode']).toLowerCase();
  if (identity === 'user') return null;

  const eventKeys = firstArray(record, ['eventKeys', 'event_keys']).filter((item): item is string => typeof item === 'string');
  const hasImMessage = eventKeys.includes('im.message.receive_v1');
  // A record that explicitly lists unrelated events is not the IM bus consumer this page compares.
  if (!identity && eventKeys.length > 0 && !hasImMessage) return null;

  const profile = firstText(record, ['profile']);
  const profileKnown = record.profile !== undefined && record.profile !== null;
  const appId = firstText(record, ['appId', 'app_id', 'appIdFingerprint', 'app_id_fingerprint', 'appRef', 'app_ref']);
  const leaseState = firstText(record, ['leaseState', 'lease_state']).toLowerCase();
  const realtime = firstText(record, ['realtimeStatus', 'realtime_status', 'realtime']).toLowerCase();
  const state = firstText(record, ['state', 'status']).toLowerCase();
  const conflictWith = firstText(record, ['conflictWith', 'conflict_with']);
  const explicitActive = firstBool(record, ['active']);
  const enabled = firstBool(record, ['enabled']);
  const inactive = leaseState === 'unconfigured' || leaseState === 'inactive' || leaseState === 'stopped'
    || realtime === 'off' || state === 'inactive' || state === 'stopped' || state === 'off';
  const busy = BUSY_STATES.has(realtime) || BUSY_STATES.has(leaseState) || BUSY_STATES.has(state) || Boolean(conflictWith);
  const active = explicitActive === true
    || (!inactive && (LIVE_STATES.has(leaseState) || LIVE_STATES.has(realtime) || LIVE_STATES.has(state)
      || busy || (source === 'lease' && state !== 'inactive')));
  if (!active && !busy && enabled !== true) return null;

  return {
    ownerId: owner,
    surface: canonicalLarkSurface(owner),
    profile,
    profileKnown,
    appId,
    active: active || busy,
    busy,
  };
}

/**
 * Pure, deterministic cross-surface reading. Missing inputs mean "unknown", never "healthy":
 * they simply contribute no evidence and therefore no finding.
 */
export function deriveUnifiedLarkStatus(input: UnifiedLarkInput = {}): UnifiedLarkStatus {
  const bridge = input.bridge ?? input.bridgeSnapshot ?? null;
  const settings = input.feishuSettings ?? null;
  const feishuStatus = input.feishuStatus ?? null;
  const push = input.pushSettings ?? null;
  const lark = input.larkSettings ?? input.larkChannel ?? null;
  const larkStatus = input.larkStatus ?? null;
  const diagnostics = input.diagnostics ?? null;

  const consumers = new Map<string, EventConsumer>();
  const addConsumer = (consumer: EventConsumer): void => {
    const key = [consumer.ownerId, compareKey(consumer.appId), compareKey(consumer.profile)].join('|');
    const previous = consumers.get(key);
    if (previous) {
      previous.active = previous.active || consumer.active;
      previous.busy = previous.busy || consumer.busy;
      return;
    }
    consumers.set(key, consumer);
  };

  // Core may expose several bindings and Goal-topic connections for the same App. Aggregate by
  // App ref so one runtime serving several groups is not mistaken for competing consumers.
  const coreApps = new Map<string, { active: boolean }>();
  for (const connection of bridge?.connections ?? []) {
    const appRef = text(connection.appRef);
    if (!appRef) continue;
    const current = coreApps.get(appRef) ?? { active: false };
    current.active = current.active || CORE_ACTIVE.has(connection.listenerStatus);
    coreApps.set(appRef, current);
  }
  for (const connection of bridge?.goalConnections ?? []) {
    const appRef = text(connection.appRef);
    if (!appRef) continue;
    const current = coreApps.get(appRef) ?? { active: false };
    current.active = current.active || CORE_ACTIVE.has(connection.listenerStatus);
    coreApps.set(appRef, current);
  }
  for (const [appRef, state] of coreApps) {
    addConsumer({ ownerId: `core:${appRef}`, surface: 'bridge', profile: appRef, profileKnown: true, appId: appRef, active: state.active, busy: false });
  }

  const feishuRealtime = feishuStatus?.realtime ?? '';
  const feishuBusy = feishuRealtime === 'busy-elsewhere';
  if (settings?.enabled === true || feishuBusy) {
    addConsumer({
      ownerId: 'feishu-chat',
      surface: 'bot',
      // FeishuChat has always used its dedicated profile; older settings omit the explicit field.
      profile: normalizeLarkProfile(settings?.profile) || 'loopx-workbench',
      profileKnown: true,
      appId: '',
      active: settings?.enabled === true && feishuRealtime !== 'off',
      busy: feishuBusy,
    });
  }

  const larkRealtime = larkStatus?.realtime ?? '';
  const larkBusy = larkRealtime === 'busy-elsewhere';
  const consumesIm = Array.isArray(lark?.events) && lark.events.includes('im.message.receive_v1');
  if ((lark?.enabled === true && consumesIm) || larkBusy) {
    addConsumer({
      ownerId: 'lark-events',
      surface: 'signals',
      profile: larkStatus?.profile !== undefined ? larkStatus.profile : normalizeLarkProfile(lark?.profile),
      // Missing settings profile still has defined inheritance semantics (`''` = CLI default).
      profileKnown: true,
      appId: larkStatus?.appId ?? '',
      active: lark?.enabled === true && consumesIm && larkRealtime !== 'off',
      busy: larkBusy,
    });
  }

  const profileRows = diagnostics && Array.isArray(diagnostics.profiles) ? diagnostics.profiles : [];
  const profileRowFor = (surface: string, ownerId?: string) => profileRows.find(row => {
    const owner = firstText(row as Record<string, unknown>, ['owner', 'surface']);
    return Boolean(owner) && (owner === ownerId || canonicalLarkSurface(owner) === surface);
  });

  if (diagnostics) {
    const diagnosticRecords = [
      ...(Array.isArray(diagnostics.surfaces) ? diagnostics.surfaces.map(item => [item, 'surface'] as const) : []),
      ...(Array.isArray(diagnostics.consumers) ? diagnostics.consumers.map(item => [item, 'surface'] as const) : []),
      ...(Array.isArray(diagnostics.leases) ? diagnostics.leases.map(item => [item, 'lease'] as const) : []),
    ];
    for (const [record, source] of diagnosticRecords) {
      const consumer = readDiagnosticRecord(record, source);
      if (!consumer) continue;
      // Track 2's separate `profiles` array can fill a profile omitted by an older lease record.
      if (!consumer.profileKnown) {
        const profileRow = profileRowFor(consumer.surface, consumer.ownerId);
        const profile = profileRow ? firstText(profileRow as Record<string, unknown>, ['profile']) : '';
        if (profileRow && profile) { consumer.profile = profile; consumer.profileKnown = true; }
      }
      addConsumer(consumer);
    }
  }

  const findings = new Map<string, UnifiedLarkFinding>();
  const pairFindings = new Map<string, UnifiedLarkFinding>();
  const addFinding = (finding: UnifiedLarkFinding): void => {
    if (!findings.has(finding.id)) findings.set(finding.id, finding);
  };
  const addSameApp = (a: EventConsumer, b: EventConsumer, matchedBy: 'appId' | 'profile' | 'explicit', value = ''): void => {
    const surfaces = sortedSurfaces([a.surface, b.surface]);
    // The snapshot, channel status and diagnostics can all describe the same runtime. One finding
    // per role pair avoids presenting duplicate evidence as two separate conflicts.
    const pairKey = surfaces.join('+');
    const previous = pairFindings.get(pairKey);
    if (previous) {
      // An explicit conflict may arrive after the snapshot-derived pair and carry the App id.
      if (!previous.profile) previous.profile = a.profile || b.profile || undefined;
      if (!previous.appId) previous.appId = a.appId || b.appId || undefined;
      return;
    }
    const owners = [a.ownerId, b.ownerId].sort();
    const finding: UnifiedLarkFinding = {
      id: `same-app-conflict:${pairKey}`,
      code: 'same-app-conflict',
      kind: 'event-bus',
      severity: 'warning',
      surfaces,
      owners,
      profile: a.profile || b.profile || undefined,
      appId: a.appId || b.appId || undefined,
      matchedBy,
    };
    pairFindings.set(pairKey, finding);
    addFinding(finding);
  };

  const activeConsumers = [...consumers.values()].filter(consumer => consumer.active);
  activeConsumers.sort((a, b) => bySurfaceRank(a.surface, b.surface) || a.ownerId.localeCompare(b.ownerId));
  for (let i = 0; i < activeConsumers.length; i++) {
    for (let j = i + 1; j < activeConsumers.length; j++) {
      const a = activeConsumers[i]!;
      const b = activeConsumers[j]!;
      if (a.ownerId === b.ownerId || a.surface === b.surface) continue;
      const sameApp = Boolean(a.appId && b.appId && compareKey(a.appId) === compareKey(b.appId));
      if (sameApp) addSameApp(a, b, 'appId', a.appId);
      else if (sameLarkProfile(a, b)) addSameApp(a, b, 'profile', a.profile);
    }
  }

  // Explicit daemon conflicts are authoritative even if one side lacked an App id/profile.
  const addExplicitConflict = (owner: string, other: string, record: Record<string, unknown>): void => {
    const profileRow = profileRowFor(canonicalLarkSurface(owner), owner);
    const profile = firstText(record, ['profile'])
      || (profileRow ? firstText(profileRow as Record<string, unknown>, ['profile']) : '');
    const appId = firstText(record, ['appId', 'app_id', 'appIdFingerprint', 'app_id_fingerprint', 'appRef', 'app_ref']);
    const peerProfile = firstText(record, ['conflictProfile', 'conflict_profile', 'otherProfile', 'other_profile', 'peerProfile', 'peer_profile']);
    const peerAppId = firstText(record, ['conflictAppId', 'conflict_app_id', 'otherAppId', 'other_app_id', 'peerAppId', 'peer_app_id']);
    addSameApp(
      { ownerId: owner, surface: canonicalLarkSurface(owner), profile, profileKnown: Boolean(profile), appId, active: true, busy: true },
      { ownerId: other, surface: canonicalLarkSurface(other), profile: peerProfile, profileKnown: Boolean(peerProfile), appId: peerAppId, active: true, busy: true },
      'explicit',
    );
  };

  if (diagnostics && Array.isArray(diagnostics.conflicts)) {
    for (const raw of diagnostics.conflicts) {
      const record = raw as Record<string, unknown>;
      const owner = firstText(record, ['owner', 'surface', 'component']) || 'diagnostic';
      const other = firstText(record, ['conflictWith', 'conflict_with', 'other', 'otherOwner']);
      if (other) addExplicitConflict(owner, other, record);
    }
  }
  // A single lease can name the owner that blocks it without the peer being in the payload.
  if (diagnostics) {
    for (const raw of [...(diagnostics.leases ?? []), ...(diagnostics.surfaces ?? []), ...(diagnostics.consumers ?? [])]) {
      const record = raw as Record<string, unknown>;
      const conflictWith = firstText(record, ['conflictWith', 'conflict_with']);
      if (!conflictWith) continue;
      const owner = firstText(record, ['owner', 'surface', 'id', 'component']) || 'diagnostic';
      addExplicitConflict(owner, conflictWith, record);
    }
  }

  const busySurfaces = new Set<string>();
  for (const consumer of consumers.values()) {
    if (!consumer.busy || busySurfaces.has(consumer.surface)) continue;
    busySurfaces.add(consumer.surface);
    addFinding({
      id: `busy-elsewhere:${consumer.surface}`,
      code: 'busy-elsewhere',
      kind: 'event-bus',
      severity: 'warning',
      surfaces: [consumer.surface],
      owners: [consumer.ownerId],
      profile: consumer.profile || undefined,
    });
  }

  const addUnpinned = (surface: 'push' | 'signals', enabled: boolean, profile: string | undefined, profileKnown = true): void => {
    if (!enabled || !profileKnown || !isUnpinnedLarkProfile(profile)) return;
    addFinding({
      id: `unpinned-profile:${surface}`,
      code: 'unpinned-profile',
      kind: 'profile',
      severity: 'warning',
      surfaces: [surface],
      owners: [surface],
      profile: '',
    });
  };
  const pushProfileRow = profileRowFor('push');
  const signalsProfileRow = profileRowFor('signals');
  const pushRowEnabled = pushProfileRow ? firstBool(pushProfileRow as Record<string, unknown>, ['enabled']) : undefined;
  const signalsRowEnabled = signalsProfileRow ? firstBool(signalsProfileRow as Record<string, unknown>, ['enabled']) : undefined;
  const pushRowProfile = pushProfileRow ? firstText(pushProfileRow as Record<string, unknown>, ['profile']) : '';
  const signalsRowProfile = signalsProfileRow ? firstText(signalsProfileRow as Record<string, unknown>, ['profile']) : '';
  addUnpinned(
    'push',
    push ? push.enabled === true : pushRowEnabled === true,
    pushRowProfile || push?.profile,
    push ? true : Boolean(pushProfileRow && pushProfileRow.profile != null),
  );
  addUnpinned(
    'signals',
    lark ? lark.enabled === true : signalsRowEnabled === true,
    signalsRowProfile || larkStatus?.profile || lark?.profile,
    lark ? true : Boolean(signalsProfileRow && signalsProfileRow.profile != null),
  );

  // Diagnostics may know about an enabled surface even when its settings endpoint is older/unavailable.
  if (diagnostics) {
    for (const raw of [...(diagnostics.surfaces ?? []), ...(diagnostics.consumers ?? [])]) {
      const record = raw as Record<string, unknown>;
      const surface = canonicalLarkSurface(firstText(record, ['surface', 'owner', 'id']));
      if (surface !== 'push' && surface !== 'signals') continue;
      // When settings loaded, its enabled flag is authoritative over a stale diagnostics entry.
      if (surface === 'push' && push) continue;
      if (surface === 'signals' && lark) continue;
      const legacyDefault = record.legacyDefault === true;
      const enabled = firstBool(record, ['enabled']) === true || legacyDefault;
      const profileKnown = record.profile !== undefined && record.profile !== null || legacyDefault;
      if (enabled) addUnpinned(surface, true, firstText(record, ['profile']), profileKnown);
    }
  }

  const ordered = [...findings.values()].sort((a, b) =>
    FINDING_RANK[a.code] - FINDING_RANK[b.code]
    || bySurfaceRank(a.surfaces[0] ?? '', b.surfaces[0] ?? '')
    || a.id.localeCompare(b.id));
  const conflicts = ordered.filter(finding => finding.kind === 'event-bus');
  const warnings = ordered.filter(finding => finding.kind === 'profile');

  const bridgeRole = roleSummary('bridge');
  bridgeRole.configured = coreApps.size > 0 || [...consumers.values()].some(c => c.surface === 'bridge');
  bridgeRole.active = [...coreApps.values()].some(app => app.active)
    || [...consumers.values()].some(c => c.surface === 'bridge' && c.active);
  bridgeRole.profile = [...consumers.values()].find(c => c.surface === 'bridge')?.profile || null;

  const botRole = roleSummary('bot');
  botRole.enabled = settings?.enabled === true;
  botRole.configured = feishuStatus?.configured === true || [...consumers.values()].some(c => c.surface === 'bot');
  botRole.active = [...consumers.values()].some(c => c.surface === 'bot' && c.active);
  botRole.profile = normalizeLarkProfile(settings?.profile) || null;
  const quick = normalizeQuickTriggers(settings?.quickTriggers);
  botRole.quickTriggersEnabled = quick.enabled;
  botRole.quickTriggerCount = quick.phrases.length;
  botRole.topicChatCount = Array.isArray(settings?.topicChats) ? settings.topicChats.length : 0;

  const signalsRole = roleSummary('signals');
  signalsRole.enabled = lark?.enabled === true;
  signalsRole.configured = lark !== null || [...consumers.values()].some(c => c.surface === 'signals');
  signalsRole.active = lark?.enabled === true;
  signalsRole.profile = normalizeLarkProfile(lark?.profile) || null;

  for (const role of [bridgeRole, botRole, signalsRole]) {
    role.warning = ordered.some(finding => finding.surfaces.includes(role.id));
  }
  const summary: UnifiedLarkStatus['summary'] = {
    bridge: bridgeRole,
    bot: botRole,
    signals: signalsRole,
    core: bridgeRole,
    workbench: botRole,
    personal: signalsRole,
  };

  return {
    findings: ordered,
    conflicts,
    warnings,
    busyElsewhere: ordered.some(finding => finding.code === 'busy-elsewhere'),
    showHealthStrip: ordered.length > 0,
    roles: [bridgeRole, botRole, signalsRole],
    summary,
  };
}

export const deriveUnifiedStatus = deriveUnifiedLarkStatus;
export const buildUnifiedLarkStatus = deriveUnifiedLarkStatus;

/** The compact three-role reading without the finding list. */
export function summarizeLarkSurfaces(input: UnifiedLarkInput = {}): UnifiedLarkStatus['summary'] {
  return deriveUnifiedLarkStatus(input).summary;
}

/** Only same-App/profile and busy-bus findings. */
export function detectLarkEventBusConflicts(input: UnifiedLarkInput = {}): UnifiedLarkFinding[] {
  return deriveUnifiedLarkStatus(input).conflicts;
}

/** Only enabled Push/Personal Signals surfaces that inherit the CLI default profile. */
export function detectUnpinnedLarkProfiles(input: UnifiedLarkInput = {}): UnifiedLarkFinding[] {
  return deriveUnifiedLarkStatus(input).warnings;
}
