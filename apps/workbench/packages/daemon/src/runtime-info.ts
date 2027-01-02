import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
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

export const WORKBENCH_BUILD_INFO_SCHEMA = 'loopx_workbench_build_info_v1';
export const WORKBENCH_BUILD_INFO_FILE = 'build-info.json';

const HEX_SHA_RE = /^[0-9a-f]{7,40}$/i;
const SELF_FILE = fileURLToPath(import.meta.url);
const SELF_DIR = dirname(SELF_FILE);
const IS_COMPILED_JS_MODULE = !/\.[cm]?tsx?$/i.test(SELF_FILE);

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

function unknownSnapshot(version: string, startedAt: string): WorkbenchRuntimeSnapshot {
  return {
    version,
    gitSha: null,
    gitShortSha: null,
    gitBranch: null,
    gitDirty: null,
    startedAt,
  };
}

function readRecordedBuildInfo(
  buildInfoPath: string,
  version: string,
  startedAt: string,
): WorkbenchRuntimeSnapshot | null {
  if (!existsSync(buildInfoPath)) return null;
  try {
    const parsed = JSON.parse(readFileSync(buildInfoPath, 'utf8')) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object' || parsed.schemaVersion !== WORKBENCH_BUILD_INFO_SCHEMA) {
      return null;
    }
    const rawSha = cleanScalar(parsed.gitSha);
    const gitSha = rawSha && HEX_SHA_RE.test(rawSha) ? rawSha.toLowerCase() : null;
    if (!gitSha) return unknownSnapshot(version, startedAt);
    const rawBranch = cleanScalar(parsed.gitBranch);
    const gitBranch = rawBranch && rawBranch !== 'HEAD' && !rawBranch.includes('\0') ? rawBranch : null;
    const gitDirty = typeof parsed.gitDirty === 'boolean' ? parsed.gitDirty : null;
    return {
      version,
      gitSha,
      gitShortSha: gitSha.slice(0, 10),
      gitBranch,
      gitDirty,
      startedAt,
    };
  } catch {
    return null;
  }
}

function isSourceDirTrackedByGit(dir: string): boolean {
  const probes = [
    'runtime-info.ts',
    'src/runtime-info.ts',
    'apps/workbench/packages/daemon/src/runtime-info.ts',
    'package.json',
  ];
  for (const rel of probes) {
    try {
      readFileSync(join(dir, rel));
    } catch {
      continue;
    }
    try {
      execFileSync('git', ['-C', dir, 'ls-files', '--error-unmatch', '--', rel], {
        encoding: 'utf8',
        timeout: 1500,
        stdio: ['ignore', 'pipe', 'ignore'],
      });
      return true;
    } catch {
      return false;
    }
  }
  const tracked = readGit(dir, ['ls-files', '--', '.']);
  return Boolean(tracked);
}

/**
 * Capture a public-safe snapshot of the running Workbench process revision once at startup.
 *
 * Authority rule:
 * - Compiled `dist/` builds read ONLY the build-time `dist/build-info.json` emitted alongside
 *   `runtime-info.js` (returning `null` / unknown if an older pre-existing `dist/` lacks that
 *   manifest). A compiled `dist/` process never queries live `git rev-parse HEAD`, because
 *   `scripts/workbench.sh` can restart an existing `dist/` after `git pull` without rebuilding.
 * - Uncompiled TypeScript source runs (`tsx watch src/index.ts`) load `.ts` directly at startup
 *   and inspect the source checkout once when no build manifest is present.
 */
export function captureWorkbenchRuntime(opts: {
  version: string;
  buildInfoPath?: string | null;
  sourceDir?: string | null;
  startedAt?: string;
}): WorkbenchRuntimeSnapshot {
  const startedAt = opts.startedAt ?? new Date().toISOString();
  if (opts.buildInfoPath !== undefined) {
    const explicitPath = opts.buildInfoPath?.trim() || null;
    if (!explicitPath) return unknownSnapshot(opts.version, startedAt);
    return readRecordedBuildInfo(explicitPath, opts.version, startedAt) ?? unknownSnapshot(opts.version, startedAt);
  }
  if (IS_COMPILED_JS_MODULE) {
    const candidateManifest = join(SELF_DIR, WORKBENCH_BUILD_INFO_FILE);
    return readRecordedBuildInfo(candidateManifest, opts.version, startedAt) ?? unknownSnapshot(opts.version, startedAt);
  }
  const dir = opts.sourceDir === undefined ? SELF_DIR : (opts.sourceDir?.trim() || null);
  if (!dir) return unknownSnapshot(opts.version, startedAt);
  const colocatedManifest = join(dir, WORKBENCH_BUILD_INFO_FILE);
  const fromManifest = readRecordedBuildInfo(colocatedManifest, opts.version, startedAt);
  if (fromManifest) return fromManifest;

  const sha = isSourceDirTrackedByGit(dir) ? readGit(dir, ['rev-parse', 'HEAD']) : null;
  const validSha = sha && HEX_SHA_RE.test(sha) ? sha.toLowerCase() : null;
  if (!validSha) return unknownSnapshot(opts.version, startedAt);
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
