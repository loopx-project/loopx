import { randomBytes } from 'node:crypto';
import { existsSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import type { IncomingMessage, ServerResponse } from 'node:http';
import type { Duplex } from 'node:stream';
import { HttpError } from './errors.js';
import type { RemoteRun } from './remote-files.js';
import { newJoinToken, RelayLink, RelayServer, relayForwardable as forwardable, type RelayFailure } from './relay.js';
import {
  bootstrapRemoteWorkbenchOverSsh,
  isSafeSshAlias,
  listConfiguredSshHosts,
  probeRemoteSshHost,
  SSH_RELAY_PORT_BASE,
  SSH_RELAY_PORT_SPAN,
  SshReverseTunnelSupervisor,
  type HostSshBridge,
  type SshBridgeDeps,
  type SshHostProbeResult,
  type SshProbeFailure,
  type SshTunnelFailure,
} from './ssh-relay-bridge.js';

/** A machine that connects out to the hub; agents, threads and files stay on that machine. */
export interface HostEntry {
  id: string;
  label: string;
  /** Only the join secret's hash is persisted. The token is returned once when adding a machine. */
  tokenHash: string;
  /** Optional Hub-managed SSH reverse tunnel that bridges a remote node back to a local hub. */
  ssh?: HostSshBridge;
}

export type HostStatus = 'connecting' | 'online' | 'offline';
export type HostFailure = RelayFailure | SshTunnelFailure | 'host_offline' | 'too_large';

export interface HostInfo {
  id: string;
  label: string;
  /** The name reported by the node, or its label before it has connected. */
  target: string;
  status: HostStatus;
  transport?: 'relay' | 'ssh_relay';
  sshAlias?: string;
  tunnelStatus?: 'connecting' | 'connected' | 'error';
  code?: HostFailure;
  error?: string;
  version?: string;
}

export interface HostRegistryOptions {
  /** `hosts.json`, or null for an in-memory registry. */
  file: string | null;
  /** Local hub HTTP port forwarded over SSH reverse tunnels (`-R`). */
  hubPort?: number;
  /** Optional SSH transport overrides (for deterministic testing). */
  ssh?: SshBridgeDeps;
}

function parseSshBridge(raw: unknown): HostSshBridge | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const obj = raw as Record<string, unknown>;
  const alias = obj.alias;
  const remotePort = obj.remotePort;
  if (
    !isSafeSshAlias(alias)
    || typeof remotePort !== 'number'
    || !Number.isInteger(remotePort)
    || remotePort < 1024
    || remotePort > 65535
  ) {
    return undefined;
  }
  return { alias, remotePort };
}

/** Registered machines and the relay connections they initiate. */
export class HostRegistry {
  private readonly entries = new Map<string, HostEntry>();
  private readonly relays = new Map<string, RelayLink>();
  private readonly tunnels = new Map<string, SshReverseTunnelSupervisor>();
  private readonly pendingAliases = new Set<string>();
  private readonly pendingIds = new Set<string>();
  private readonly pendingPorts = new Set<number>();
  private readonly pendingRelays = new Set<RelayLink>();
  private readonly pendingTunnels = new Set<SshReverseTunnelSupervisor>();
  private disposed = false;
  readonly relay = new RelayServer(() => [...this.relays.values(), ...this.pendingRelays]);
  private readonly file: string | null;
  private readonly hubPort: number | null;
  private readonly sshDeps: SshBridgeDeps;

  constructor(opts: HostRegistryOptions) {
    this.file = opts.file;
    this.hubPort = typeof opts.hubPort === 'number' && Number.isInteger(opts.hubPort) && opts.hubPort > 0
      ? opts.hubPort
      : null;
    this.sshDeps = opts.ssh ?? {};
    if (this.file && existsSync(this.file)) {
      try {
        const parsed = JSON.parse(readFileSync(this.file, 'utf8'));
        let legacy = false;
        for (const h of Array.isArray(parsed.hosts) ? parsed.hosts : []) {
          if (h && typeof h.id === 'string' && typeof h.tokenHash === 'string' && (!h.transport || h.transport === 'relay')) {
            const ssh = parseSshBridge(h.ssh);
            const entry: HostEntry = {
              id: h.id,
              label: typeof h.label === 'string' && h.label ? h.label : h.id,
              tokenHash: h.tokenHash,
              ...(ssh ? { ssh } : {}),
            };
            this.entries.set(h.id, entry);
            this.relays.set(h.id, new RelayLink(h.id, h.tokenHash));
            if (ssh && this.hubPort) {
              const tunnel = new SshReverseTunnelSupervisor(ssh.alias, ssh.remotePort, this.hubPort, this.sshDeps);
              this.tunnels.set(h.id, tunnel);
              tunnel.start();
            }
          } else if (h && (h.transport === 'ssh' || typeof h.target === 'string' || typeof h.socket === 'string')) {
            legacy = true;
          }
        }
        if (legacy) console.warn('warning: SSH machines are no longer supported; add them again in Machines and configure each node to connect to this hub. hosts.json has not been changed.');
      } catch {
        console.warn('warning: hosts.json is not valid JSON; no other machines are connected');
      }
    }
  }

  list(): HostInfo[] {
    return [...this.entries.values()].map((entry) => this.info(entry));
  }

  /** Explicit, shell-safe Host aliases discovered from the local OpenSSH config. */
  sshAliases(): string[] {
    return listConfiguredSshHosts(this.sshDeps.sshConfigPath);
  }

  /** Read-only pre-flight check of a configured SSH host before joining it. */
  async probeSsh(aliasInput: unknown): Promise<SshHostProbeResult> {
    const alias = typeof aliasInput === 'string' ? aliasInput.trim() : '';
    if (!isSafeSshAlias(alias)) throw new HttpError(400, 'a valid SSH host alias is required');
    if (!this.sshAliases().includes(alias)) {
      throw new HttpError(400, `unknown SSH host alias: ${alias}`);
    }
    return probeRemoteSshHost(alias, this.sshDeps);
  }

  /** Creates a join token without contacting the node. */
  add(input: { label?: unknown }): HostInfo & { token: string } {
    const label = typeof input?.label === 'string' ? input.label.trim().slice(0, 60) : '';
    if (!label) throw new HttpError(400, 'label is required');
    const id = this.freeId(label);
    const { token, hash } = newJoinToken(id);
    const entry: HostEntry = { id, label, tokenHash: hash };
    this.save([...this.entries.values(), entry]);
    this.entries.set(id, entry);
    this.relays.set(id, new RelayLink(id, hash));
    return { ...this.info(entry), token };
  }

  /**
   * Connects a configured SSH host as a full interactive Relay node using a
   * Hub-supervised SSH reverse tunnel (`-R`), after verifying remote prerequisites.
   */
  async addSsh(input: { alias?: unknown; label?: unknown }): Promise<HostInfo> {
    if (this.disposed) {
      throw new HttpError(503, 'host registry is shutting down');
    }
    const alias = typeof input?.alias === 'string' ? input.alias.trim() : '';
    if (!isSafeSshAlias(alias)) throw new HttpError(400, 'a valid SSH host alias is required');
    if (!this.sshAliases().includes(alias)) {
      throw new HttpError(400, `unknown SSH host alias: ${alias}`);
    }
    if (!this.hubPort) {
      throw new HttpError(503, 'SSH-bridged relay is unavailable because the hub port is not configured');
    }
    if (this.pendingAliases.has(alias)) {
      throw new HttpError(409, `SSH host ${alias} is already being added`);
    }
    for (const existing of this.entries.values()) {
      if (existing.ssh?.alias === alias) {
        throw new HttpError(409, `SSH host ${alias} is already added`);
      }
    }

    const rawLabel = typeof input?.label === 'string' ? input.label.trim().slice(0, 60) : '';
    const label = rawLabel || alias;
    // Reserve alias, id, and remote port synchronously before any await so
    // concurrent SSH or manual joins can never collide on the same key or port.
    this.pendingAliases.add(alias);
    const id = this.freeId(label);
    this.pendingIds.add(id);
    let remotePort: number | null = null;
    let relay: RelayLink | null = null;
    let tunnel: SshReverseTunnelSupervisor | null = null;

    try {
      const probe = await probeRemoteSshHost(alias, this.sshDeps);
      if (this.disposed) {
        throw new HttpError(503, 'host registry is shutting down');
      }
      if (!probe.ok) {
        throw new HttpError(422, probe.error || `SSH host ${alias} is not ready`, {
          code: probe.code ?? 'ssh_failed',
          alias,
          ...(probe.remediationCommand ? { remediationCommand: probe.remediationCommand } : {}),
          ...(probe.details ? { details: probe.details } : {}),
        });
      }

      remotePort = this.freeRemotePort();
      this.pendingPorts.add(remotePort);
      const { token, hash } = newJoinToken(id);
      const entry: HostEntry = { id, label, tokenHash: hash, ssh: { alias, remotePort } };
      relay = new RelayLink(id, hash);
      tunnel = new SshReverseTunnelSupervisor(alias, remotePort, this.hubPort, this.sshDeps);
      this.pendingTunnels.add(tunnel);

      tunnel.start();
      try {
        await tunnel.waitUntilReady();
      } catch (err) {
        tunnel.stop();
        const tunnelErr = err as Error & { sshCode?: SshTunnelFailure };
        throw new HttpError(502, tunnelErr.message, {
          code: tunnelErr.sshCode ?? 'ssh_failed',
          alias,
        });
      }

      if (this.disposed) {
        tunnel.stop();
        throw new HttpError(503, 'host registry is shutting down');
      }

      // Expose only a provisional RelayLink during remote bootstrap so the node's initial
      // handshake is accepted immediately without leaking an uncommitted host into entries/save().
      this.pendingRelays.add(relay);
      try {
        await bootstrapRemoteWorkbenchOverSsh({ alias, remotePort, joinToken: token }, this.sshDeps);
      } catch (err) {
        this.pendingRelays.delete(relay);
        this.pendingTunnels.delete(tunnel);
        relay.stop();
        tunnel.stop();
        const bootErr = err as Error & { sshCode?: SshProbeFailure; remediationCommand?: string };
        throw new HttpError(422, bootErr.message, {
          code: bootErr.sshCode ?? 'ssh_failed',
          alias,
          ...(bootErr.remediationCommand ? { remediationCommand: bootErr.remediationCommand } : {}),
        });
      }

      if (this.disposed) {
        this.pendingRelays.delete(relay);
        this.pendingTunnels.delete(tunnel);
        relay.stop();
        tunnel.stop();
        throw new HttpError(503, 'host registration was cancelled before completion');
      }

      // Persist the candidate snapshot before publishing durable in-memory maps so a failed
      // local save never leaves an unpersisted host, live tunnel, or lingering 409 alias lock.
      try {
        this.save([...this.entries.values(), entry]);
      } catch (err) {
        this.pendingRelays.delete(relay);
        this.pendingTunnels.delete(tunnel);
        relay.stop();
        tunnel.stop();
        throw err;
      }

      this.pendingRelays.delete(relay);
      this.pendingTunnels.delete(tunnel);
      this.entries.set(id, entry);
      this.relays.set(id, relay);
      this.tunnels.set(id, tunnel);
      return this.info(entry);
    } finally {
      this.pendingAliases.delete(alias);
      this.pendingIds.delete(id);
      if (remotePort !== null) this.pendingPorts.delete(remotePort);
      if (relay !== null) this.pendingRelays.delete(relay);
      if (tunnel !== null) this.pendingTunnels.delete(tunnel);
    }
  }

  remove(id: string): void {
    if (!this.entries.has(id)) throw new HttpError(404, 'machine not found');
    const remaining = [...this.entries.values()].filter((entry) => entry.id !== id);
    this.save(remaining);
    this.entries.delete(id);
    this.relays.get(id)?.stop();
    this.relays.delete(id);
    this.tunnels.get(id)?.stop();
    this.tunnels.delete(id);
  }

  /** Refreshes connection state and nudges any supervised SSH reverse tunnel to reconnect now. */
  async reconnect(id: string): Promise<HostInfo> {
    const entry = this.entries.get(id);
    if (!entry) throw new HttpError(404, 'machine not found');
    const tunnel = this.tunnels.get(id);
    if (tunnel) tunnel.reconnect();
    return this.info(entry);
  }

  /** Streams request and response bodies, including event streams, through the node. */
  proxy(id: string, path: string, req: IncomingMessage, res: ServerResponse): Promise<void> {
    const relay = this.relays.get(id);
    if (!relay) throw new HttpError(404, 'machine not found');
    return this.proxyRelay(relay, path, req, res);
  }

  /** Runs a collaboration or operator command on the node; file content travels on stdin. */
  exec(id: string, command: string, opts: { input?: string; timeoutMs?: number; maxBytes?: number } = {}): Promise<RemoteRun> {
    const relay = this.relays.get(id);
    if (!relay) return Promise.reject(new HttpError(404, 'machine not found'));
    return relay.exec(command, opts);
  }

  /** Requests JSON from the node on behalf of this daemon, including collaboration. */
  call<T = unknown>(id: string, method: string, path: string, body?: unknown): Promise<T> {
    const relay = this.relays.get(id);
    if (!relay) return Promise.reject(new HttpError(404, 'machine not found'));
    return this.callRelay<T>(relay, method, path, body);
  }

  /** The caller checks the desktop ticket before forwarding the WebSocket handshake. */
  upgrade(id: string, path: string, req: IncomingMessage, socket: Duplex, head: Buffer): boolean {
    return this.relays.get(id)?.upgrade(path, req, socket, head) ?? false;
  }

  private async proxyRelay(relay: RelayLink, path: string, req: IncomingMessage, res: ServerResponse): Promise<void> {
    const length = req.headers['content-length'];
    const hasBody = length !== undefined ? Number(length) > 0 : Boolean(req.headers['transfer-encoding']);
    const abort = new AbortController();
    const gone = () => abort.abort();
    res.on('close', gone);
    let up;
    try {
      up = await relay.request({ method: req.method ?? 'GET', path, headers: forwardable(req.headers, ['authorization', 'host', 'content-length']) }, hasBody ? req : null, { signal: abort.signal });
    } catch (err) {
      // Ended from this side: nothing is wrong with the machine.
      if (abort.signal.aborted) return;
      throw err;
    } finally {
      res.off('close', gone);
    }
    const body = up.body;
    res.writeHead(up.status, forwardable(up.headers));
    body.pipe(res);
    await new Promise<void>((resolve) => {
      res.on('close', () => {
        body.destroy();
        resolve();
      });
      body.on('error', () => res.destroy());
    });
  }

  private async callRelay<T>(relay: RelayLink, method: string, path: string, body?: unknown): Promise<T> {
    const payload = body === undefined ? null : Buffer.from(JSON.stringify(body));
    const up = await relay.request({ method, path, headers: payload ? { 'content-type': 'application/json' } : {} }, payload, { releaseReadOnDisconnect: true });
    const chunks: Buffer[] = [];
    for await (const c of up.body) chunks.push(c as Buffer);
    const text = Buffer.concat(chunks).toString('utf8');
    let value: any;
    try { value = text ? JSON.parse(text) : undefined; } catch { value = undefined; }
    if (up.status >= 400) throw new HttpError(up.status, value?.error ?? `HTTP ${up.status}`);
    return value as T;
  }

  dispose(): void {
    this.disposed = true;
    for (const relay of this.relays.values()) relay.stop();
    for (const relay of this.pendingRelays) relay.stop();
    this.pendingRelays.clear();
    for (const tunnel of this.tunnels.values()) tunnel.stop();
    for (const tunnel of this.pendingTunnels) tunnel.stop();
    this.pendingTunnels.clear();
  }

  private info(entry: HostEntry): HostInfo {
    const relay = this.relays.get(entry.id);
    const tunnel = this.tunnels.get(entry.id)?.info();
    const relayOnline = relay?.status === 'online';
    let status: HostStatus = relay?.status ?? 'offline';
    let code: HostFailure | undefined = relay?.code;
    let error: string | undefined = relay?.error;

    if (!relayOnline && tunnel) {
      if (tunnel.state === 'connecting') {
        status = 'connecting';
        code = undefined;
        error = undefined;
      } else if (tunnel.state === 'error') {
        status = 'offline';
        code = tunnel.code ?? 'ssh_failed';
        error = tunnel.error;
      }
    }

    return {
      id: entry.id,
      label: entry.label,
      target: relay?.hostname ?? (entry.ssh ? `ssh://${entry.ssh.alias}` : entry.label),
      status,
      ...(entry.ssh ? { transport: 'ssh_relay' as const, sshAlias: entry.ssh.alias } : {}),
      ...(tunnel && tunnel.state !== 'stopped' ? { tunnelStatus: tunnel.state } : {}),
      ...(code ? { code } : {}),
      ...(error ? { error } : {}),
      ...(relay?.version ? { version: relay.version } : {}),
    };
  }

  private freeRemotePort(): number {
    const used = new Set<number>(this.pendingPorts);
    for (const entry of this.entries.values()) {
      if (entry.ssh) used.add(entry.ssh.remotePort);
    }
    for (let port = SSH_RELAY_PORT_BASE; port < SSH_RELAY_PORT_BASE + SSH_RELAY_PORT_SPAN; port += 1) {
      if (!used.has(port)) return port;
    }
    throw new HttpError(503, 'no free remote relay port is available for another SSH machine');
  }

  private freeId(name: string): string {
    const raw = name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40) || 'host';
    const slug = raw === 'ssh' ? 'ssh-host' : raw;
    let id = slug;
    for (let n = 2; this.entries.has(id) || this.pendingIds.has(id); n++) id = `${slug}-${n}`;
    return id;
  }

  private save(hosts: Iterable<HostEntry> = this.entries.values()): void {
    if (!this.file) return;
    const tmp = `${this.file}.tmp-${process.pid}-${randomBytes(6).toString('hex')}`;
    try {
      writeFileSync(tmp, `${JSON.stringify({ hosts: [...hosts] }, null, 2)}\n`, { mode: 0o600 });
      renameSync(tmp, this.file);
    } catch (err) {
      try { rmSync(tmp, { force: true }); } catch { /* ignore temp cleanup failure */ }
      throw err;
    }
  }
}
