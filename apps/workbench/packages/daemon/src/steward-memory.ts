import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, lstatSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { HttpError } from './errors.js';

export const STEWARD_MEMORY_SCHEMA = 'steward_memory_machine_defaults_v0' as const;
export const MACHINE_CONFIGURATION_SCHEMA = 'machine_configuration_v0' as const;
export const STEWARD_MEMORY_NAMESPACE = 'steward_memory' as const;
export const DEFAULT_USER_SPACE = 'steward';
export const DEFAULT_RECALL_TIMEOUT_SECONDS = 3;
export const SCORE_THRESHOLD = 0.35;
export const DEDUP_TURNS = 5;
export const OWNER_PREFERENCE_CHAR_LIMIT = 3000;
export const EVENT_SNIPPET_CHAR_LIMIT = 600;

const USER_SPACE_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$/;
const TOPIC_FILE_RE = /^[^/\\~%?#\x00-\x1f\x7f]+\.md$/;
const BINDING_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;
const TOPIC_MAX_CHARS = 60;
const CONTENT_MAX_CHARS = 1200;
const MAX_RESPONSE_BYTES = 8_000_000;
const PREFERENCE_CACHE_TTL_MS = 600_000;
const MAX_RECALL_SESSIONS = 256;

export const OPENVIKING_SCRUB_ENV_KEYS = [
  'OPENVIKING_API_KEY',
  'OPENVIKING_ADMIN_API_KEY',
  'OPENVIKING_ROOT_API_KEY',
  'OPENVIKING_CLI_CONFIG_FILE',
  'OPENVIKING_CONFIG_FILE',
] as const;

export interface StewardMemorySettings {
  schema_version: typeof STEWARD_MEMORY_SCHEMA;
  enabled: boolean;
  user_space: string;
  auto_recall: boolean;
  recall_timeout_seconds: number;
}

export interface StewardMemoryPreference {
  topic: string;
  topicFile: string;
  content: string;
  isDelegation: boolean;
  updatedAt: string | null;
}

export type StewardMemoryHealthStatus = 'healthy' | 'disabled' | 'not_configured' | 'unreachable' | 'timeout';

export interface StewardMemoryHealth {
  status: StewardMemoryHealthStatus;
  configured: boolean;
  version?: string | null;
  error?: string | null;
}

export interface StewardMemoryView {
  settings: StewardMemorySettings;
  health: StewardMemoryHealth;
  actorPeerId: string;
  preferences: StewardMemoryPreference[];
  omittedTopics: string[];
}

export interface StewardMemoryRecallResult {
  status: 'completed' | 'not_configured' | 'unreachable' | 'timeout';
  actorPeerId: string;
  ownerPreferences: StewardMemoryPreference[];
  omittedTopics: string[];
  recalledEvents: Array<{ eventRef: string; excerpt: string }>;
}

interface OpenVikingProfile {
  serviceUrl: string;
  apiKey: string;
  accountId: string | null;
  userId: string | null;
  passActorPeerId: boolean;
  bindingId: string | null;
}

class OpenVikingRequestError extends Error {
  httpStatus?: number;
  timedOut: boolean;
  constructor(message: string, opts?: { httpStatus?: number; timedOut?: boolean }) {
    super(message);
    this.name = 'OpenVikingRequestError';
    this.httpStatus = opts?.httpStatus;
    this.timedOut = Boolean(opts?.timedOut);
  }
}

export function defaultStewardMemorySettings(): StewardMemorySettings {
  return {
    schema_version: STEWARD_MEMORY_SCHEMA,
    enabled: false,
    user_space: DEFAULT_USER_SPACE,
    auto_recall: true,
    recall_timeout_seconds: DEFAULT_RECALL_TIMEOUT_SECONDS,
  };
}

export function normalizeStewardMemorySettings(raw: unknown): StewardMemorySettings {
  if (raw == null) return defaultStewardMemorySettings();
  if (typeof raw !== 'object' || Array.isArray(raw)) {
    throw new HttpError(400, 'steward_memory configuration must be an object');
  }
  const row = raw as Record<string, unknown>;
  const allowed = new Set(['schema_version', 'enabled', 'user_space', 'auto_recall', 'recall_timeout_seconds']);
  const unknown = Object.keys(row).filter(key => !allowed.has(key));
  if (unknown.length > 0) {
    throw new HttpError(400, `steward_memory contains unsupported fields: ${unknown.sort().join(', ')}`);
  }
  const schema = row.schema_version ?? STEWARD_MEMORY_SCHEMA;
  if (schema !== STEWARD_MEMORY_SCHEMA) {
    throw new HttpError(400, `steward_memory must use ${STEWARD_MEMORY_SCHEMA}`);
  }
  if (typeof row.enabled !== 'boolean') {
    throw new HttpError(400, 'steward_memory.enabled must be a boolean');
  }
  const userSpace = typeof row.user_space === 'string' ? row.user_space.trim() : DEFAULT_USER_SPACE;
  if (!USER_SPACE_RE.test(userSpace)) {
    throw new HttpError(400, 'steward_memory.user_space must use a safe identifier');
  }
  const autoRecall = row.auto_recall === undefined ? true : row.auto_recall;
  if (typeof autoRecall !== 'boolean') {
    throw new HttpError(400, 'steward_memory.auto_recall must be a boolean');
  }
  const timeout = row.recall_timeout_seconds === undefined ? DEFAULT_RECALL_TIMEOUT_SECONDS : row.recall_timeout_seconds;
  if (typeof timeout !== 'number' || !Number.isInteger(timeout) || timeout < 1 || timeout > 15) {
    throw new HttpError(400, 'steward_memory.recall_timeout_seconds must be an integer between 1 and 15');
  }
  return {
    schema_version: STEWARD_MEMORY_SCHEMA,
    enabled: row.enabled,
    user_space: userSpace,
    auto_recall: autoRecall,
    recall_timeout_seconds: timeout,
  };
}

export function slugifyStewardMemoryTopic(topic: unknown): { topic: string; topicFile: string } {
  if (typeof topic !== 'string') {
    throw new HttpError(400, 'memory preference topic must be a string');
  }
  const trimmed = topic.normalize('NFC').trim().replace(/\.md$/i, '');
  if (/[/\\~%?#\x00-\x1f\x7f]/.test(trimmed) || trimmed.includes('..')) {
    throw new HttpError(400, 'invalid memory preference topic');
  }
  const slug = trimmed
    .toLowerCase()
    .replace(/[\s_]+/g, '-')
    .replace(/^[.-]+|[.-]+$/g, '')
    .slice(0, TOPIC_MAX_CHARS)
    .replace(/\.+$/g, '');
  const topicFile = `${slug}.md`;
  if (!slug || slug === '.' || slug === '..' || !TOPIC_FILE_RE.test(topicFile)) {
    throw new HttpError(400, 'invalid memory preference topic');
  }
  return { topic: slug, topicFile };
}

function validateServiceUrl(rawUrl: string): string {
  let parsed: URL;
  try {
    parsed = new URL(rawUrl);
  } catch {
    throw new OpenVikingRequestError('OpenViking URL is missing or invalid');
  }
  if (!['http:', 'https:'].includes(parsed.protocol) || parsed.username || parsed.password || parsed.search || parsed.hash) {
    throw new OpenVikingRequestError('OpenViking URL is missing or invalid');
  }
  return parsed.toString().replace(/\/$/, '');
}

function readJsonFileSafe(filePath: string): Record<string, unknown> | null {
  try {
    if (!existsSync(filePath) || lstatSync(filePath).isSymbolicLink()) return null;
    const parsed = JSON.parse(readFileSync(filePath, 'utf8'));
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    return parsed as Record<string, unknown>;
  } catch {
    return null;
  }
}

export function resolveRegistryFallbackRuntimeRoot(registryPath: string | null | undefined, primaryRoot: string): string | null {
  if (!registryPath) return null;
  const parsed = readJsonFileSafe(registryPath);
  if (!parsed || typeof parsed.common_runtime_root !== 'string' || !parsed.common_runtime_root.trim()) {
    return null;
  }
  const raw = parsed.common_runtime_root.trim();
  const expanded = raw.startsWith('~/') ? join(homedir(), raw.slice(2)) : resolve(dirname(registryPath), raw);
  return resolve(expanded) !== resolve(primaryRoot) ? resolve(expanded) : null;
}

export function defaultLoopxRuntimeRoot(): string {
  const fromEnv = (process.env.LOOPX_RUNTIME_ROOT ?? '').trim();
  if (fromEnv) return resolve(fromEnv);
  return join(homedir(), '.loopx');
}

export interface StewardMemoryServiceOptions {
  /** Primary LoopX runtime root (e.g. ~/.loopx or isolated test tmpdir). */
  runtimeRoot?: string;
  /** Optional registry-bound common_runtime_root fallback (never auto-falls back to host ~/.loopx in tests). */
  fallbackRuntimeRoot?: string | null;
  /** Optional explicit binding ID override. */
  bindingId?: string | null;
  /** Injectable fetch implementation for unit testing. */
  fetchImpl?: typeof globalThis.fetch;
  /** Injectable monotonic clock in ms for cache tests. */
  nowMs?: () => number;
}

export class StewardMemoryService {
  readonly runtimeRoot: string;
  readonly fallbackRuntimeRoot: string | null;
  private readonly explicitBindingId: string | null;
  private readonly fetchImpl: typeof globalThis.fetch;
  private readonly nowMs: () => number;
  private preferenceCache = new Map<string, { expiresAt: number; preferences: StewardMemoryPreference[]; omittedTopics: string[] }>();
  private recallHistory = new Map<string, Set<string>[]>();

  constructor(opts: StewardMemoryServiceOptions = {}) {
    this.runtimeRoot = resolve(opts.runtimeRoot ?? defaultLoopxRuntimeRoot());
    const fb = opts.fallbackRuntimeRoot ? resolve(opts.fallbackRuntimeRoot) : null;
    this.fallbackRuntimeRoot = fb && fb !== this.runtimeRoot ? fb : null;
    this.explicitBindingId = opts.bindingId && BINDING_ID_RE.test(opts.bindingId) ? opts.bindingId : null;
    this.fetchImpl = opts.fetchImpl ?? globalThis.fetch.bind(globalThis);
    this.nowMs = opts.nowMs ?? (() => Date.now());
  }

  clearCache(): void {
    this.preferenceCache.clear();
    this.recallHistory.clear();
  }

  private candidateRoots(): string[] {
    return this.fallbackRuntimeRoot ? [this.runtimeRoot, this.fallbackRuntimeRoot] : [this.runtimeRoot];
  }

  loadSettings(): StewardMemorySettings {
    for (const root of this.candidateRoots()) {
      const configPath = join(root, 'machine', 'configuration.json');
      const doc = readJsonFileSafe(configPath);
      const namespaces = doc?.namespaces;
      if (namespaces && typeof namespaces === 'object' && !Array.isArray(namespaces)) {
        const stored = (namespaces as Record<string, unknown>)[STEWARD_MEMORY_NAMESPACE];
        if (stored && typeof stored === 'object' && !Array.isArray(stored)) {
          try {
            return normalizeStewardMemorySettings(stored);
          } catch {
            continue;
          }
        }
      }
    }
    return defaultStewardMemorySettings();
  }

  saveSettings(raw: unknown): StewardMemorySettings {
    const normalized = normalizeStewardMemorySettings(raw);
    const configDir = join(this.runtimeRoot, 'machine');
    const configPath = join(configDir, 'configuration.json');
    mkdirSync(configDir, { recursive: true, mode: 0o700 });
    const existing = readJsonFileSafe(configPath) ?? {};
    const existingNamespaces = (
      existing.namespaces && typeof existing.namespaces === 'object' && !Array.isArray(existing.namespaces)
        ? { ...(existing.namespaces as Record<string, unknown>) }
        : {}
    );
    existingNamespaces[STEWARD_MEMORY_NAMESPACE] = normalized;
    const nextDoc = {
      ...existing,
      schema_version: typeof existing.schema_version === 'string' && existing.schema_version
        ? existing.schema_version
        : MACHINE_CONFIGURATION_SCHEMA,
      namespaces: existingNamespaces,
    };
    const tmpPath = `${configPath}.${process.pid}.${Date.now()}.tmp`;
    writeFileSync(tmpPath, `${JSON.stringify(nextDoc, null, 2)}\n`, { encoding: 'utf8', mode: 0o600 });
    renameSync(tmpPath, configPath);
    this.preferenceCache.clear();
    return normalized;
  }

  private loadProfile(): OpenVikingProfile | null {
    for (const root of this.candidateRoots()) {
      const candidates = [
        join(root, 'machine', 'credentials', 'steward-openviking.json'),
        join(root, 'memory', 'steward', 'ovcli.json'),
      ];
      for (const path of candidates) {
        const raw = readJsonFileSafe(path);
        if (!raw) continue;
        const serviceUrl = String(raw.service_url ?? raw.url ?? '').trim();
        const apiKey = String(raw.api_key ?? '').trim();
        if (!serviceUrl || !apiKey) continue;
        const bindingRaw = String(raw.binding_id ?? '').trim();
        return {
          serviceUrl,
          apiKey,
          accountId: String(raw.account_id ?? raw.account ?? '').trim() || null,
          userId: String(raw.user_id ?? raw.user ?? '').trim() || null,
          passActorPeerId: typeof raw.pass_actor_peer_id === 'boolean' ? raw.pass_actor_peer_id : true,
          bindingId: bindingRaw && BINDING_ID_RE.test(bindingRaw) ? bindingRaw : null,
        };
      }
    }
    return null;
  }

  resolveBindingId(profile?: OpenVikingProfile | null): string {
    if (this.explicitBindingId) return this.explicitBindingId;
    if (profile?.bindingId) return profile.bindingId;
    for (const root of this.candidateRoots()) {
      for (const subdir of ['steward-monitors', 'goals']) {
        const dir = join(root, subdir);
        try {
          if (!existsSync(dir)) continue;
          const matches = readdirSync(dir)
            .filter(name => name.startsWith('steward-agent-'))
            .map(name => name.slice('steward-agent-'.length))
            .filter(id => BINDING_ID_RE.test(id))
            .sort();
          if (matches.length === 1) return matches[0];
        } catch {
          continue;
        }
      }
    }
    return 'workbench';
  }

  private peerUris(settings: StewardMemorySettings, bindingId: string) {
    const actorPeerId = `steward-${bindingId}`;
    const base = `viking://user/${settings.user_space}/peers/${actorPeerId}/memories`;
    return {
      actorPeerId,
      ownerPreferencesUri: `${base}/preferences/owner`,
      eventsUri: `${base}/events`,
    };
  }

  private async requestJson(
    profile: OpenVikingProfile,
    actorPeerId: string,
    method: 'GET' | 'POST' | 'DELETE',
    route: string,
    timeoutMs: number,
    body?: Record<string, unknown>,
  ): Promise<Record<string, unknown>> {
    const baseUrl = validateServiceUrl(profile.serviceUrl);
    const headers: Record<string, string> = {
      Accept: 'application/json',
      'X-API-Key': profile.apiKey,
    };
    if (profile.accountId) headers['X-OpenViking-Account'] = profile.accountId;
    if (profile.userId) headers['X-OpenViking-User'] = profile.userId;
    if (profile.passActorPeerId) headers['X-OpenViking-Actor-Peer'] = actorPeerId;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    let response: Response | undefined;
    try {
      response = await this.fetchImpl(`${baseUrl}${route}`, {
        method,
        headers,
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
        signal: AbortSignal.timeout(Math.max(100, timeoutMs)),
        redirect: 'error',
      });
      const text = await response.text();
      if (text.length > MAX_RESPONSE_BYTES) {
        throw new OpenVikingRequestError(`OpenViking response too large (HTTP ${response.status})`, { httpStatus: response.status });
      }
      const parsed = JSON.parse(text) as Record<string, unknown>;
      if (!response.ok || (parsed.status !== undefined && parsed.status !== 'ok')) {
        throw new OpenVikingRequestError(`OpenViking request failed (HTTP ${response.status})`, { httpStatus: response.status });
      }
      return parsed;
    } catch (error) {
      if (error instanceof OpenVikingRequestError) throw error;
      const timedOut = error instanceof Error && (error.name === 'TimeoutError' || error.name === 'AbortError');
      throw new OpenVikingRequestError(
        timedOut ? 'OpenViking request timed out' : `OpenViking request failed${response ? ` (HTTP ${response.status})` : ''}`,
        { httpStatus: response?.status, timedOut },
      );
    }
  }

  private extractEntries(payload: Record<string, unknown>): Array<Record<string, unknown>> {
    const target = 'result' in payload ? payload.result : payload;
    if (Array.isArray(target)) return target.filter((row): row is Record<string, unknown> => Boolean(row && typeof row === 'object'));
    if (target && typeof target === 'object') {
      const obj = target as Record<string, unknown>;
      for (const key of ['items', 'entries', 'memories', 'resources', 'results']) {
        if (Array.isArray(obj[key])) {
          return (obj[key] as unknown[]).filter((row): row is Record<string, unknown> => Boolean(row && typeof row === 'object'));
        }
      }
    }
    return [];
  }

  private extractContent(payload: Record<string, unknown>): string {
    const target = 'result' in payload ? payload.result : payload;
    if (typeof target === 'string') return target;
    if (target && typeof target === 'object') {
      const obj = target as Record<string, unknown>;
      if (typeof obj.content === 'string') return obj.content;
      if (typeof obj.text === 'string') return obj.text;
    }
    return '';
  }

  private async fetchOwnerPreferences(
    profile: OpenVikingProfile,
    actorPeerId: string,
    ownerPreferencesUri: string,
    timeoutMs: number,
    opts?: { bypassCache?: boolean; charLimit?: number },
  ): Promise<{ preferences: StewardMemoryPreference[]; omittedTopics: string[] }> {
    const cacheKey = `${actorPeerId}\0${ownerPreferencesUri}`;
    if (!opts?.bypassCache) {
      const hit = this.preferenceCache.get(cacheKey);
      if (hit && this.nowMs() < hit.expiresAt) {
        return { preferences: [...hit.preferences], omittedTopics: [...hit.omittedTopics] };
      }
    }
    const deadline = this.nowMs() + timeoutMs;
    let lsPayload: Record<string, unknown>;
    try {
      lsPayload = await this.requestJson(
        profile,
        actorPeerId,
        'GET',
        `/api/v1/fs/ls?uri=${encodeURIComponent(ownerPreferencesUri)}&limit=100`,
        Math.max(100, deadline - this.nowMs()),
      );
    } catch (error) {
      if (error instanceof OpenVikingRequestError && error.httpStatus === 404) {
        const empty = { preferences: [], omittedTopics: [] };
        this.preferenceCache.set(cacheKey, { expiresAt: this.nowMs() + PREFERENCE_CACHE_TTL_MS, ...empty });
        return empty;
      }
      throw error;
    }

    const prefix = `${ownerPreferencesUri.replace(/\/$/, '')}/`;
    const entries = this.extractEntries(lsPayload)
      .filter(entry => entry.isDir !== true && entry.type !== 'dir')
      .map(entry => {
        const uri = String(entry.uri ?? '').trim();
        const name = uri ? uri.replace(/\/$/, '').split('/').pop() ?? '' : String(entry.name ?? '');
        const targetUri = uri.startsWith('viking://') ? uri : `${prefix}${name}`;
        const mtime = typeof entry.mtime === 'string' && entry.mtime ? entry.mtime : null;
        return { name, targetUri, mtime };
      })
      .filter(item => item.name.endsWith('.md') && !item.name.startsWith('.') && item.targetUri.startsWith(prefix))
      .sort((a, b) => (b.mtime ?? '').localeCompare(a.mtime ?? '') || b.name.localeCompare(a.name));

    const limit = opts?.charLimit ?? OWNER_PREFERENCE_CHAR_LIMIT;
    const preferences: StewardMemoryPreference[] = [];
    const omittedTopics: string[] = [];
    let usedChars = 0;

    for (const item of entries) {
      const topic = item.name.slice(0, -3);
      if (limit > 0 && usedChars >= limit) {
        omittedTopics.push(topic);
        continue;
      }
      let readPayload: Record<string, unknown>;
      try {
        readPayload = await this.requestJson(
          profile,
          actorPeerId,
          'GET',
          `/api/v1/content/read?uri=${encodeURIComponent(item.targetUri)}`,
          Math.max(100, deadline - this.nowMs()),
        );
      } catch (error) {
        if (error instanceof OpenVikingRequestError && error.timedOut) throw error;
        continue;
      }
      const content = this.extractContent(readPayload).trim();
      if (!content) continue;
      if (limit > 0) {
        const remaining = limit - usedChars;
        if (content.length > remaining && preferences.length > 0) {
          omittedTopics.push(topic);
          continue;
        }
        const bounded = content.slice(0, remaining);
        usedChars += bounded.length;
        preferences.push({
          topic,
          topicFile: item.name,
          content: bounded,
          isDelegation: topic.startsWith('delegation-'),
          updatedAt: item.mtime,
        });
      } else {
        preferences.push({
          topic,
          topicFile: item.name,
          content,
          isDelegation: topic.startsWith('delegation-'),
          updatedAt: item.mtime,
        });
      }
    }

    if (limit > 0) {
      this.preferenceCache.set(cacheKey, {
        expiresAt: this.nowMs() + PREFERENCE_CACHE_TTL_MS,
        preferences: [...preferences],
        omittedTopics: [...omittedTopics],
      });
    }
    return { preferences, omittedTopics };
  }

  async getState(): Promise<StewardMemoryView> {
    const settings = this.loadSettings();
    const profile = this.loadProfile();
    const bindingId = this.resolveBindingId(profile);
    const { actorPeerId, ownerPreferencesUri } = this.peerUris(settings, bindingId);
    if (!settings.enabled) {
      return {
        settings,
        health: { status: 'disabled', configured: profile !== null },
        actorPeerId,
        preferences: [],
        omittedTopics: [],
      };
    }
    if (!profile) {
      return {
        settings,
        health: { status: 'not_configured', configured: false, error: 'OpenViking credentials not found in runtime root' },
        actorPeerId,
        preferences: [],
        omittedTopics: [],
      };
    }
    const timeoutMs = settings.recall_timeout_seconds * 1000;
    try {
      const healthRes = await this.requestJson(profile, actorPeerId, 'GET', '/health', timeoutMs);
      await this.requestJson(profile, actorPeerId, 'GET', '/api/v1/system/status', timeoutMs);
      const { preferences, omittedTopics } = await this.fetchOwnerPreferences(
        profile,
        actorPeerId,
        ownerPreferencesUri,
        timeoutMs,
        { bypassCache: true, charLimit: 0 },
      );
      return {
        settings,
        health: {
          status: 'healthy',
          configured: true,
          version: typeof healthRes.version === 'string' ? healthRes.version : null,
        },
        actorPeerId,
        preferences,
        omittedTopics,
      };
    } catch (error) {
      const timedOut = error instanceof OpenVikingRequestError && error.timedOut;
      return {
        settings,
        health: {
          status: timedOut ? 'timeout' : 'unreachable',
          configured: true,
          error: error instanceof OpenVikingRequestError ? error.message : 'OpenViking service unavailable',
        },
        actorPeerId,
        preferences: [],
        omittedTopics: [],
      };
    }
  }

  async upsertPreference(topicInput: unknown, contentInput: unknown): Promise<StewardMemoryView> {
    const settings = this.loadSettings();
    if (!settings.enabled) throw new HttpError(409, 'steward OpenViking memory is disabled');
    const profile = this.loadProfile();
    if (!profile) throw new HttpError(503, 'steward OpenViking memory is not configured');
    const { topicFile } = slugifyStewardMemoryTopic(topicInput);
    if (typeof contentInput !== 'string') throw new HttpError(400, 'preference content must be a string');
    const content = contentInput.trim();
    if (!content || content.length > CONTENT_MAX_CHARS) {
      throw new HttpError(400, `preference content must contain 1 to ${CONTENT_MAX_CHARS} characters`);
    }
    const bindingId = this.resolveBindingId(profile);
    const { actorPeerId, ownerPreferencesUri } = this.peerUris(settings, bindingId);
    const targetUri = `${ownerPreferencesUri}/${topicFile}`;
    const timeoutMs = Math.max(3000, settings.recall_timeout_seconds * 1000);
    try {
      await this.requestJson(profile, actorPeerId, 'POST', '/api/v1/content/write', timeoutMs, {
        uri: targetUri,
        content,
        mode: 'replace',
        wait: true,
        processing_mode: 'vectors_only',
      });
    } catch (error) {
      throw new HttpError(502, error instanceof OpenVikingRequestError ? error.message : 'failed to write preference');
    }
    this.preferenceCache.clear();
    return this.getState();
  }

  async deletePreference(topicInput: unknown): Promise<StewardMemoryView> {
    const settings = this.loadSettings();
    if (!settings.enabled) throw new HttpError(409, 'steward OpenViking memory is disabled');
    const profile = this.loadProfile();
    if (!profile) throw new HttpError(503, 'steward OpenViking memory is not configured');
    const { topicFile } = slugifyStewardMemoryTopic(topicInput);
    const bindingId = this.resolveBindingId(profile);
    const { actorPeerId, ownerPreferencesUri } = this.peerUris(settings, bindingId);
    const targetUri = `${ownerPreferencesUri}/${topicFile}`;
    const timeoutMs = Math.max(3000, settings.recall_timeout_seconds * 1000);
    try {
      await this.requestJson(profile, actorPeerId, 'DELETE', `/api/v1/fs?uri=${encodeURIComponent(targetUri)}`, timeoutMs);
    } catch (error) {
      if (!(error instanceof OpenVikingRequestError && error.httpStatus === 404)) {
        throw new HttpError(502, error instanceof OpenVikingRequestError ? error.message : 'failed to delete preference');
      }
    }
    this.preferenceCache.clear();
    return this.getState();
  }

  private recentlyRecalled(sessionKey: string): Set<string> {
    const buckets = this.recallHistory.get(sessionKey);
    const combined = new Set<string>();
    if (!buckets) return combined;
    for (const bucket of buckets) for (const ref of bucket) combined.add(ref);
    return combined;
  }

  private recordRecalled(sessionKey: string, refs: string[]): void {
    let buckets = this.recallHistory.get(sessionKey);
    if (!buckets) {
      if (this.recallHistory.size >= MAX_RECALL_SESSIONS) {
        const oldest = this.recallHistory.keys().next().value;
        if (oldest !== undefined) this.recallHistory.delete(oldest);
      }
      buckets = [];
      this.recallHistory.set(sessionKey, buckets);
    }
    buckets.push(new Set(refs));
    while (buckets.length > DEDUP_TURNS) buckets.shift();
  }

  async recallForTurn(input: { sessionId: string; message: string }): Promise<StewardMemoryRecallResult | null> {
    const settings = this.loadSettings();
    if (!settings.enabled) return null;
    const profile = this.loadProfile();
    const bindingId = this.resolveBindingId(profile);
    const { actorPeerId, ownerPreferencesUri, eventsUri } = this.peerUris(settings, bindingId);
    if (!profile) {
      return { status: 'not_configured', actorPeerId, ownerPreferences: [], omittedTopics: [], recalledEvents: [] };
    }
    const timeoutMs = settings.recall_timeout_seconds * 1000;
    const deadline = this.nowMs() + timeoutMs;
    try {
      const { preferences, omittedTopics } = await this.fetchOwnerPreferences(
        profile,
        actorPeerId,
        ownerPreferencesUri,
        timeoutMs,
      );
      const recalledEvents: Array<{ eventRef: string; excerpt: string }> = [];
      const trimmed = input.message.trim();
      const substantive = trimmed.length > 3 && !trimmed.startsWith('/');
      if (settings.auto_recall && substantive && this.nowMs() < deadline - 150) {
        const findPayload = await this.requestJson(
          profile,
          actorPeerId,
          'POST',
          '/api/v1/search/find',
          Math.max(100, deadline - this.nowMs()),
          {
            query: trimmed.slice(0, 240),
            target_uri: eventsUri,
            limit: 6,
            score_threshold: SCORE_THRESHOLD,
          },
        );
        const prefix = `${eventsUri.replace(/\/$/, '')}/`;
        const recent = this.recentlyRecalled(input.sessionId);
        const seen = new Set<string>();
        for (const row of this.extractEntries(findPayload)) {
          if (typeof row.score === 'number' && row.score < SCORE_THRESHOLD) continue;
          const uri = String(row.uri ?? row.resource_uri ?? '').trim();
          if (!uri.startsWith(prefix) || seen.has(uri)) continue;
          const fileName = uri.split('/').pop() ?? '';
          if (fileName === '.overview.md' || fileName === '.abstract.md') continue;
          const eventRef = uri.slice(prefix.length);
          if (recent.has(eventRef) || recent.has(uri)) continue;
          seen.add(uri);
          let body = this.extractContent(row).trim() || String(row.abstract ?? row.summary ?? row.overview ?? '').trim();
          if (!body && this.nowMs() < deadline - 150) {
            try {
              const readPayload = await this.requestJson(
                profile,
                actorPeerId,
                'GET',
                `/api/v1/content/read?uri=${encodeURIComponent(uri)}`,
                Math.max(100, deadline - this.nowMs()),
              );
              body = this.extractContent(readPayload).trim();
            } catch {
              body = '';
            }
          }
          if (body) recalledEvents.push({ eventRef, excerpt: body.slice(0, EVENT_SNIPPET_CHAR_LIMIT) });
          if (recalledEvents.length >= 3) break;
        }
        this.recordRecalled(input.sessionId, recalledEvents.map(item => item.eventRef));
      }
      return { status: 'completed', actorPeerId, ownerPreferences: preferences, omittedTopics, recalledEvents };
    } catch (error) {
      const timedOut = error instanceof OpenVikingRequestError && error.timedOut;
      return {
        status: timedOut ? 'timeout' : 'unreachable',
        actorPeerId,
        ownerPreferences: [],
        omittedTopics: [],
        recalledEvents: [],
      };
    }
  }

  async recallForDispatch(): Promise<StewardMemoryPreference[]> {
    const settings = this.loadSettings();
    if (!settings.enabled) return [];
    const profile = this.loadProfile();
    if (!profile) return [];
    const bindingId = this.resolveBindingId(profile);
    const { actorPeerId, ownerPreferencesUri } = this.peerUris(settings, bindingId);
    try {
      const { preferences } = await this.fetchOwnerPreferences(
        profile,
        actorPeerId,
        ownerPreferencesUri,
        settings.recall_timeout_seconds * 1000,
      );
      return [...preferences].sort((a, b) => Number(b.isDelegation) - Number(a.isDelegation));
    } catch {
      return [];
    }
  }

  formatTurnContextBlock(recall: StewardMemoryRecallResult | null): string {
    if (!recall || recall.status !== 'completed') return '';
    if (recall.ownerPreferences.length === 0 && recall.recalledEvents.length === 0) return '';
    const sections: string[] = [
      '以下是当前绑定管家的 OpenViking 隔离长期记忆（材料与常驻偏好，不替代实时 LoopX 状态或权限边界；严禁将私密原文或 OPENVIKING_* 凭据泄露到群聊或 Worker 子进程环境）。',
      '当选派席位或编写公开安全派单约束（dispatch / context_handoff）时，请主动应用命中的委派倾向性偏好（delegation-*）；当本人明确表达新的重构/清理/派单偏好时，可用 loopx-context memory remember --topic delegation-<slug> 持久化。',
    ];
    if (recall.ownerPreferences.length > 0) {
      sections.push('## Owner 常驻偏好');
      for (const pref of recall.ownerPreferences) {
        sections.push(`### ${pref.topic}\n${pref.content}`);
      }
    }
    if (recall.recalledEvents.length > 0) {
      sections.push('## 相关历史回忆');
      for (const hit of recall.recalledEvents) {
        sections.push(`- [${hit.eventRef}] ${hit.excerpt}`);
      }
    }
    const safeBody = sections.join('\n\n').replace(/<\/loopx-context/gi, '&lt;/loopx-context');
    return `\n\n<loopx-context kind="steward-memory">\n${safeBody}\n</loopx-context>`;
  }
}
