import { useCallback, useEffect, useState } from 'react';
import { Api, type HostFailure, type HostInfo } from './api';
import { t } from './i18n';

const HOST_KEY = 'calli.host';

/** The machine this device was last looking at; null is the hub's own. */
export function loadHost(): string | null {
  try {
    return localStorage.getItem(HOST_KEY) || null;
  } catch {
    return null;
  }
}

export function saveHost(id: string | null): void {
  try {
    if (id) localStorage.setItem(HOST_KEY, id);
    else localStorage.removeItem(HOST_KEY);
  } catch {
    // Not remembered, still switched.
  }
}

export const hostStatus = (status: HostInfo['status']): string => t(`hosts.status.${status}`);

/** Explains the node's connection state and how to restore it. */
export function hostProblem(code: HostFailure | undefined, detail?: string): string {
  switch (code) {
    case 'not_joined': return t('hosts.error.notJoined');
    case 'relay_lost': return t('hosts.error.relayLost');
    case 'auth': return t('hosts.error.sshAuth');
    case 'host_key': return t('hosts.error.sshHostKey');
    case 'unreachable': return t('hosts.error.sshUnreachable');
    case 'forward_denied': return t('hosts.error.sshForwardDenied');
    case 'no_ssh': return t('hosts.error.noSsh');
    case 'ssh_failed': return detail ? `${t('hosts.error.sshFailed')} (${detail})` : t('hosts.error.sshFailed');
    default: return t('hosts.error.other');
  }
}

// Switching machines remounts the app; what was known about the machines carries over, so the
// switcher does not blink out and in.
let known: HostInfo[] = [];
let knownLoaded = false;
let knownSshAliases: string[] = [];
let knownSshLoaded = false;

/** How often the machines are asked about while the page is in front. */
const HOSTS_POLL_MS = 10_000;

/** Explicit SSH Host aliases discovered locally from ~/.ssh/config (read-only, no SSH traffic). */
export function useSshAliases(token: string): { aliases: string[]; loaded: boolean; reload: () => Promise<void> } {
  const [state, setState] = useState({ aliases: knownSshAliases, loaded: knownSshLoaded });
  const reload = useCallback(async () => {
    if (!token) return;
    try {
      const { aliases } = await new Api(token).sshHostAliases();
      const changed = !knownSshLoaded || JSON.stringify(aliases) !== JSON.stringify(knownSshAliases);
      knownSshAliases = aliases;
      knownSshLoaded = true;
      if (changed) setState({ aliases, loaded: true });
    } catch {
      if (!knownSshLoaded) {
        knownSshLoaded = true;
        setState({ aliases: knownSshAliases, loaded: true });
      }
    }
  }, [token]);

  useEffect(() => {
    void reload();
  }, [reload]);

  return { ...state, reload };
}

/**
 * The hub's other machines, kept fresh. `loaded` is false until the hub has answered once: until
 * then nothing can be said about a machine, not even that it is gone.
 */
export function useHosts(token: string): { hosts: HostInfo[]; loaded: boolean; reload: () => Promise<void> } {
  const [state, setState] = useState({ hosts: known, loaded: knownLoaded });
  const reload = useCallback(async () => {
    if (!token) return;
    try {
      const hosts = await new Api(token).hosts();
      const changed = !knownLoaded || JSON.stringify(hosts) !== JSON.stringify(known);
      known = hosts;
      knownLoaded = true;
      if (changed) setState({ hosts, loaded: true });
    } catch {
      // A hub that cannot say keeps what the page last heard.
    }
  }, [token]);

  useEffect(() => {
    void reload();
    const timer = setInterval(() => {
      if (!document.hidden) void reload();
    }, HOSTS_POLL_MS);
    const onVisible = () => {
      if (!document.hidden) void reload();
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [reload]);

  return { ...state, reload };
}
