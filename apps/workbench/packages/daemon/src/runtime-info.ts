import { execFileSync } from 'node:child_process';
import { coreJson } from './adapters/loopx/core.js';
import { localCore } from './adapters/loopx/proxy.js';

export interface WorkbenchRuntimeSnapshot {
  version: string;
  gitSha: string | null;
  gitShortSha: string | null;
  gitBranch: string | null;
  gitDirty: boolean | null;
  startedAt: string;
}

export interface CoreRuntimeReadiness {
  configured: boolean;
  reachable: boolean;
  state: string | null;
  packageVersion: string | null;
  releaseId: string | null;
  sourceRevision: string | null;
  sourceShortRevision: string | null;
}

export interface RuntimeInfoResponse {
  workbench: WorkbenchRuntimeSnapshot;
  core: CoreRuntimeReadiness;
  checkedAt: string;
}

const HEX_SHA_RE = /^[0-9a-f]{7,40}$/i;

function readGit(cwd: string, args: string[]): string | null {
  try {
    const out = execFileSync('git', ['-C', cwd, ...args], {
      encoding: 'utf8',
      timeout: 1500,
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    const trimmed = out.trim();
    return trimmed || null;
  } catch {
    return null;
  }
}

/**
 * Capture a public-safe snapshot of the running Workbench process revision once at startup.
 * Freezing at startup matches Core's runtime_identity invariant: a later `git pull` on disk
 * must never retag an older process with bytes it has not loaded.
 */
export function captureWorkbenchRuntime(opts: {
  version: string;
  sourceDir?: string | null;
  startedAt?: string;
}): WorkbenchRuntimeSnapshot {
  const startedAt = opts.startedAt ?? new Date().toISOString();
  const dir = opts.sourceDir?.trim() || null;
  if (!dir) {
    return {
      version: opts.version,
      gitSha: null,
      gitShortSha: null,
      gitBranch: null,
      gitDirty: null,
      startedAt,
    };
  }
  const sha = readGit(dir, ['rev-parse', 'HEAD']);
  const validSha = sha && HEX_SHA_RE.test(sha) ? sha.toLowerCase() : null;
  if (!validSha) {
    return {
      version: opts.version,
      gitSha: null,
      gitShortSha: null,
      gitBranch: null,
      gitDirty: null,
      startedAt,
    };
  }
  const branchRaw = readGit(dir, ['rev-parse', '--abbrev-ref', 'HEAD']);
  const gitBranch = branchRaw && branchRaw !== 'HEAD' ? branchRaw : null;
  let gitDirty: boolean | null = null;
  try {
    const statusOut = execFileSync('git', ['-C', dir, 'status', '--porcelain', '--untracked-files=no'], {
      encoding: 'utf8',
      timeout: 1500,
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    gitDirty = statusOut.trim().length > 0;
  } catch {
    gitDirty = null;
  }
  return {
    version: opts.version,
    gitSha: validSha,
    gitShortSha: validSha.slice(0, 10),
    gitBranch,
    gitDirty,
    startedAt,
  };
}

function cleanScalar(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const trimmed = value.trim();
  return trimmed || null;
}

interface CoreReadinessPayload {
  ok?: unknown;
  state?: unknown;
  runtime_identity?: {
    package_version?: unknown;
    release_id?: unknown;
    source_revision?: unknown;
  } | null;
}

/** Probe LoopX Core's public-safe readiness identity without leaking local paths or scan roots. */
export async function probeCoreReadiness(coreEndpoint?: URL | null): Promise<CoreRuntimeReadiness> {
  if (!coreEndpoint || !localCore(coreEndpoint)) {
    return {
      configured: Boolean(coreEndpoint),
      reachable: false,
      state: null,
      packageVersion: null,
      releaseId: null,
      sourceRevision: null,
      sourceShortRevision: null,
    };
  }
  try {
    const payload = await coreJson<CoreReadinessPayload>(
      '/api/chat/readiness',
      { timeoutMs: 2000 },
      coreEndpoint,
    );
    const id = payload?.runtime_identity && typeof payload.runtime_identity === 'object'
      ? payload.runtime_identity
      : null;
    const rawRev = cleanScalar(id?.source_revision);
    const sourceRevision = rawRev && HEX_SHA_RE.test(rawRev) ? rawRev.toLowerCase() : null;
    return {
      configured: true,
      reachable: payload?.ok === true,
      state: cleanScalar(payload?.state),
      packageVersion: cleanScalar(id?.package_version),
      releaseId: cleanScalar(id?.release_id),
      sourceRevision,
      sourceShortRevision: sourceRevision ? sourceRevision.slice(0, 10) : null,
    };
  } catch {
    return {
      configured: true,
      reachable: false,
      state: null,
      packageVersion: null,
      releaseId: null,
      sourceRevision: null,
      sourceShortRevision: null,
    };
  }
}

export async function readRuntimeInfo(
  workbench: WorkbenchRuntimeSnapshot,
  coreEndpoint?: URL | null,
): Promise<RuntimeInfoResponse> {
  const core = await probeCoreReadiness(coreEndpoint);
  return {
    workbench,
    core,
    checkedAt: new Date().toISOString(),
  };
}
