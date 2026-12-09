/**
 * Shared LoopX Core API path resolver for local and remote Hub-connected hosts.
 *
 * Mirrors `hostPath()` in `../api.ts` so every LoopX Web client (`/api/loopx/*`)
 * targets the currently selected machine's daemon proxy without duplicating URL
 * logic or breaking local-host parity when no remote host is active.
 */

let activeLoopxHostId: string | null = null;

function normalizeHostId(hostId: string | null | undefined): string | null {
  if (typeof hostId !== 'string') return null;
  const trimmed = hostId.trim();
  return trimmed.length > 0 ? trimmed : null;
}

export function setLoopxHostId(hostId: string | null | undefined): void {
  activeLoopxHostId = normalizeHostId(hostId);
}

export function getLoopxHostId(): string | null {
  return activeLoopxHostId;
}

export function loopxApiPath(path: string, hostId?: string | null): string {
  const effectiveHost = hostId === undefined ? activeLoopxHostId : normalizeHostId(hostId);
  if (!effectiveHost || !path.startsWith('/api/') || path.startsWith('/api/hosts/')) {
    return path;
  }
  return `/api/hosts/${encodeURIComponent(effectiveHost)}/proxy/${path.slice('/api/'.length)}`;
}
