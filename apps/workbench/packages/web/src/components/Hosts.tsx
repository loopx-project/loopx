import { useEffect, useMemo, useState } from 'react';
import { Api, ApiError, AuthError, type HostInfo } from '../api';
import { hostProblem, hostStatus } from '../hosts';
import { todayTokens, totalTokens } from '../machine-usage';
import { compactLabel } from '../observability';
import { Dialog } from './Dialog';
import { SettingsSection, usePageDraft } from './PageNavigation';
import { IconCheck, IconChevron, IconComputer, IconCopy, IconGlobe, IconPlus, IconServer, IconSettings } from './icons';
import { Popover } from './Popover';
import { copyText } from '../clipboard';
import { t } from '../i18n';

/** The lines a machine that connects out needs, shown once: the token is not kept anywhere to show again. */
function JoinSettings({ label, token, onDone }: { label: string; token: string; onDone: () => void }) {
  const text = `LOOPX_WORKBENCH_HUB_URL=${window.location.origin}\nLOOPX_WORKBENCH_HUB_TOKEN=${token}`;
  const [copied, setCopied] = useState(false);
  return (
    <div className="host-join" role="status">
      <p>{t('hosts.relayStep', label)}</p>
      <pre className="host-join-lines">{text}</pre>
      <p className="host-foot">{t('hosts.relayOnce')}</p>
      <div className="host-join-actions">
        <button type="button" className="ghost" onClick={() => void copyText(text).then((ok) => setCopied(ok))}>
          <IconCopy size={15} />{copied ? t('common.copied') : t('common.copy')}
        </button>
        <button type="button" className="primary" onClick={onDone}>{t('hosts.relayDone')}</button>
      </div>
    </div>
  );
}

/** Every machine's tokens today, one read for the line above the list and each row's number.
 *  A machine that is down cannot answer; its number waits as a dash, not as a zero. */
function useTodays(api: Api, token: string, machines: Array<{ key: string; host: HostInfo | null }>): Map<string, number | null> {
  const [todays, setTodays] = useState<Map<string, number | null>>(new Map());
  useEffect(() => {
    // The detail page asks for nothing; answering would only churn (an empty read still lands
    // as a new Map, and a fresh empty machines array re-arms the effect on every render).
    if (machines.length === 0) return;
    let alive = true;
    const read = async () => {
      const next = new Map<string, number | null>();
      await Promise.all(machines.map(async (machine) => {
        if (machine.host?.status === 'offline') {
          next.set(machine.key, null);
          return;
        }
        try {
          // In the demo the local machine is the demo api itself: nothing else is there to answer.
          const machineApi = api.demo && !machine.host ? api : new Api(token, '', machine.host?.id ?? null);
          const day = await machineApi.machineUsage(24);
          if (alive) next.set(machine.key, totalTokens(todayTokens(day)));
        } catch {
          next.set(machine.key, null);
        }
      }));
      if (alive) setTodays(next);
    };
    void read();
    const timer = setInterval(() => { if (!document.hidden) void read(); }, 60_000);
    return () => { alive = false; clearInterval(timer); };
  }, [api, token, machines]);
  return todays;
}

/** A machine's tokens today as the number on its row: reading the usage is separate from managing
 *  the machine, so the number is a button of its own and never touches the row's actions. */
function MachineToday({ today, onOpen }: { today: number | null; onOpen: () => void }) {
  return <button type="button" className="host-today" disabled={today === null} title={t('machine.today')} aria-label={t('machine.openUsage')} onClick={onOpen}>
    {today === null ? '—' : compactLabel(today)}
  </button>;
}

const StatusDot = ({ status }: { status: HostInfo['status'] }) => (
  <span className={`host-dot ${status}`} role="img" aria-label={hostStatus(status)} title={hostStatus(status)} />
);

interface SwitcherProps {
  hosts: HostInfo[];
  /** The machine on screen; null is the hub's own. */
  current: string | null;
  onPick: (id: string | null) => void;
  /** Every machine's threads in one list instead of one machine's. */
  all?: boolean;
  /** Offers that merged list as a tab of its own, first. */
  onAll?: () => void;
}

export interface SshJoinDiagnostic {
  alias: string;
  message: string;
  remediationCommand?: string;
}

/** Chooses where a new conversation runs, next to its project rather than only in the sidebar. */
export function MachinePicker({
  hosts,
  current,
  onPick,
  onManage,
  sshAliases = [],
  connectingSshAlias = null,
  onConnectSsh,
}: SwitcherProps & {
  onManage: () => void;
  sshAliases?: string[];
  connectingSshAlias?: string | null;
  onConnectSsh?: (alias: string) => void;
}) {
  const selected = hosts.find((host) => host.id === current);
  const label = connectingSshAlias
    ? t('hosts.connectingTo', connectingSshAlias)
    : current
      ? t('hosts.remote', selected?.label ?? t('hosts.status.connecting'))
      : t('hosts.local');
  const discoveredSsh = useMemo(() => {
    const connected = new Set(hosts.map((host) => host.sshAlias).filter((alias): alias is string => Boolean(alias)));
    return sshAliases.filter((alias) => !connected.has(alias));
  }, [hosts, sshAliases]);
  return (
    <Popover label={t('hosts.where')} triggerLabel={t('hosts.pick')} triggerClassName="context-btn machine-trigger" triggerTitle={label}
      trigger={<>
        {current || connectingSshAlias ? <IconGlobe size={15} /> : <IconComputer size={15} />}
        <span>{label}</span>
        {(current || connectingSshAlias) && <StatusDot status={connectingSshAlias ? 'connecting' : (selected?.status ?? 'connecting')} />}
        <IconChevron size={12} open />
      </>}
    >
      {(close) => <>
        <div className="pop-title">{t('hosts.where')}</div>
        <button type="button" role="menuitemradio" aria-checked={current === null} className="pop-item compact" onClick={() => { close(); onPick(null); }}>
          <span className="pop-item-icon"><IconComputer size={17} /></span>
          <span className="pop-item-text"><span className="pop-item-label">{t('hosts.local')}</span><span className="pop-item-hint">{t('hosts.localHint')}</span></span>
          {current === null && <span className="pop-item-check"><IconCheck size={16} /></span>}
        </button>
        {hosts.length > 0 && <div className="pop-sep">{t('hosts.remoteMachines')}</div>}
        {hosts.map((host) => <button key={host.id} type="button" role="menuitemradio" aria-checked={current === host.id} className="pop-item compact" title={host.target}
          onClick={() => { close(); onPick(host.id); }}>
          <span className="pop-item-icon"><IconGlobe size={17} /></span>
          <span className="pop-item-text"><span className="pop-item-label">{host.label}</span><span className="pop-item-hint machine-status"><StatusDot status={host.status} />{hostStatus(host.status)}</span></span>
          {current === host.id && <span className="pop-item-check"><IconCheck size={16} /></span>}
        </button>)}
        {onConnectSsh && discoveredSsh.length > 0 && (
          <>
            <div className="pop-sep">{t('hosts.sshDiscovered')}</div>
            <div className="host-pop-ssh-list">
              {discoveredSsh.map((alias) => {
                const isConnecting = connectingSshAlias === alias;
                return (
                  <button
                    key={alias}
                    type="button"
                    role="menuitem"
                    className="pop-item compact"
                    disabled={Boolean(connectingSshAlias)}
                    onClick={() => { close(); onConnectSsh(alias); }}
                  >
                    <span className="pop-item-icon"><IconServer size={16} /></span>
                    <span className="pop-item-text">
                      <span className="pop-item-label">{alias}</span>
                      <span className="pop-item-hint">{isConnecting ? t('hosts.sshConnecting') : t('hosts.sshQuickConnectHint')}</span>
                    </span>
                  </button>
                );
              })}
            </div>
          </>
        )}
        <div className="pop-divider" role="separator" />
        <button type="button" role="menuitem" className="pop-item compact" onClick={() => { close(); onManage(); }}>
          <span className="pop-item-icon"><IconSettings size={17} /></span>
          <span className="pop-item-label">{t('hosts.manage')}</span>
        </button>
      </>}
    </Popover>
  );
}

/** Which machine the list below is of, like the row on top of Codex's phone app. Absent until a machine is added. */
export function HostSwitcher({ hosts, current, onPick, all = false, onAll }: SwitcherProps) {
  if (hosts.length === 0) return null;
  // With every machine merged into the list, none of them is the one picked.
  const at = (id: string | null) => !all && id === current;
  return (
    <div className="host-switch" role="tablist" aria-label={t('hosts.machines')}>
      {onAll && (
        <button type="button" role="tab" aria-selected={all} className={`host-chip${all ? ' active' : ''}`} onClick={() => onAll()}>
          <span className="host-chip-name">{t('hosts.all')}</span>
        </button>
      )}
      <button type="button" role="tab" aria-selected={at(null)} className={`host-chip${at(null) ? ' active' : ''}`} onClick={() => onPick(null)}>
        <StatusDot status="online" />
        <span className="host-chip-name">{t('hosts.local')}</span>
      </button>
      {hosts.map((h) => (
        <button
          key={h.id}
          type="button"
          role="tab"
          aria-selected={at(h.id)}
          className={`host-chip${at(h.id) ? ' active' : ''}`}
          title={h.target}
          onClick={() => onPick(h.id)}
        >
          <StatusDot status={h.status} />
          <span className="host-chip-name">{h.label}</span>
        </button>
      ))}
    </div>
  );
}

/** What the main area says while the machine on screen cannot be reached. Its threads are over there, so there is nothing else to show. */
export function HostDown({ host, onRetry }: { host: HostInfo; onRetry: () => Promise<unknown> }) {
  const [trying, setTrying] = useState(false);
  const connecting = trying || host.status === 'connecting';
  return (
    <div className="empty host-down">
      <div className="host-down-body">
        <h2>{connecting ? t('hosts.connectingTo', host.label) : t('hosts.cannotReach', host.label)}</h2>
        {!connecting && <p>{hostProblem(host.code, host.error)}</p>}
        <button
          className="ghost"
          disabled={connecting}
          onClick={() => {
            setTrying(true);
            void onRetry().finally(() => setTrying(false));
          }}
        >
          {t('common.retry')}
        </button>
      </div>
    </div>
  );
}

interface PanelProps {
  api: Api;
  /** For asking each machine its own usage: the page's token, which every proxy call reuses. */
  token: string;
  hosts: HostInfo[];
  sshAliases?: string[];
  initialSshDiagnostic?: SshJoinDiagnostic | null;
  onClearInitialSshDiagnostic?: () => void;
  /** Opens the machine's usage detail on the machines page: reading it is separate from managing it. */
  onOpenUsage: (machine: string | null) => void;
  /** Called after machines were added, removed or retried, so the rest of the page hears of it. */
  onChanged: () => Promise<void>;
  onClose: () => void;
  onError: (e: unknown) => void;
}

/** Registered machines, with join settings for nodes that connect out. */
export function HostsPanel({
  api,
  token,
  hosts,
  sshAliases,
  initialSshDiagnostic,
  onClearInitialSshDiagnostic,
  onOpenUsage,
  onChanged,
  onError,
}: PanelProps) {
  const machines = useMemo(() => [
    { key: 'local', host: null as HostInfo | null, label: t('hosts.local') },
    ...hosts.map((host) => ({ key: host.id, host, label: host.label || host.target })),
  ], [hosts]);
  const todays = useTodays(api, token, machines);
  return (
    <HostsList
      api={api}
      hosts={hosts}
      providedSshAliases={sshAliases}
      initialSshDiagnostic={initialSshDiagnostic}
      onClearInitialSshDiagnostic={onClearInitialSshDiagnostic}
      machines={machines}
      todays={todays}
      onOpenUsage={onOpenUsage}
      onChanged={onChanged}
      onError={onError}
    />
  );
}

const DISCOVERED_PREVIEW_LIMIT = 5;

/** The list itself: today over every machine in one line, one row per machine, and the adding. */
function HostsList({
  api,
  hosts,
  providedSshAliases,
  initialSshDiagnostic,
  onClearInitialSshDiagnostic,
  machines,
  todays,
  onOpenUsage,
  onChanged,
  onError,
}: {
  api: Api;
  hosts: HostInfo[];
  providedSshAliases?: string[];
  initialSshDiagnostic?: SshJoinDiagnostic | null;
  onClearInitialSshDiagnostic?: () => void;
  machines: Array<{ key: string; host: HostInfo | null; label: string }>;
  todays: Map<string, number | null>;
  onOpenUsage: (machine: string | null) => void;
  onChanged: () => Promise<void>;
  onError: (e: unknown) => void;
}) {
  const [showAdd, setShowAdd] = useState(false);
  const [addMode, setAddMode] = useState<'ssh' | 'manual'>('manual');
  const [fetchedSshAliases, setFetchedSshAliases] = useState<string[]>([]);
  const [sshAliasesLoaded, setSshAliasesLoaded] = useState(Boolean(providedSshAliases));
  const [sshAlias, setSshAlias] = useState('');
  const [sshLabel, setSshLabel] = useState('');
  const [sshFilter, setSshFilter] = useState('');
  const [showAllDiscovered, setShowAllDiscovered] = useState(false);
  const [sshBusyAlias, setSshBusyAlias] = useState<string | null>(null);
  const [sshDiagnostic, setSshDiagnostic] = useState<SshJoinDiagnostic | null>(initialSshDiagnostic ?? null);
  const [copiedRemediation, setCopiedRemediation] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [removing, setRemoving] = useState<HostInfo | null>(null);
  /** The name of a machine that will connect out, and its join settings once created. */
  const [relayLabel, setRelayLabel] = useState('');
  const [creating, setCreating] = useState(false);
  const [joined, setJoined] = useState<{ label: string; token: string } | null>(null);
  const [relayError, setRelayError] = useState('');
  const sshAliases = providedSshAliases ?? fetchedSshAliases;
  const connectedSshAliases = useMemo(
    () => new Set(hosts.map((h) => h.sshAlias).filter((alias): alias is string => Boolean(alias))),
    [hosts],
  );
  const unjoinedSshAliases = useMemo(
    () => sshAliases.filter((alias) => !connectedSshAliases.has(alias)),
    [sshAliases, connectedSshAliases],
  );
  const filteredSshAliases = useMemo(() => {
    const query = sshFilter.trim().toLowerCase();
    if (!query) return unjoinedSshAliases;
    return unjoinedSshAliases.filter((alias) => alias.toLowerCase().includes(query));
  }, [sshFilter, unjoinedSshAliases]);
  const visibleDiscoveredSsh = useMemo(() => {
    if (showAllDiscovered || sshFilter.trim()) return filteredSshAliases;
    const head = filteredSshAliases.slice(0, DISCOVERED_PREVIEW_LIMIT);
    if (sshDiagnostic && !head.includes(sshDiagnostic.alias) && filteredSshAliases.includes(sshDiagnostic.alias)) {
      return [sshDiagnostic.alias, ...head.slice(0, DISCOVERED_PREVIEW_LIMIT - 1)];
    }
    return head;
  }, [filteredSshAliases, showAllDiscovered, sshDiagnostic, sshFilter]);
  const sshBusy = sshBusyAlias !== null;
  // An unread token is as much unsaved as a typed name: leaving would lose it.
  usePageDraft(Boolean(relayLabel.trim() || sshLabel.trim() || joined), busy !== null || creating || sshBusy);

  useEffect(() => {
    if (initialSshDiagnostic) {
      setSshDiagnostic(initialSshDiagnostic);
      setCopiedRemediation(false);
      onClearInitialSshDiagnostic?.();
    }
  }, [initialSshDiagnostic, onClearInitialSshDiagnostic]);

  useEffect(() => {
    if (providedSshAliases !== undefined || sshAliasesLoaded || api.demo) return;
    let alive = true;
    void api.sshHostAliases()
      .then(({ aliases }) => {
        if (!alive) return;
        setFetchedSshAliases(aliases);
        setSshAliasesLoaded(true);
      })
      .catch(() => {
        if (alive) setSshAliasesLoaded(true);
      });
    return () => { alive = false; };
  }, [api, providedSshAliases, sshAliasesLoaded]);

  useEffect(() => {
    if (sshAliases.length === 0) return;
    const firstAvailable = unjoinedSshAliases[0] ?? sshAliases[0] ?? '';
    setSshAlias((current) => (current && sshAliases.includes(current) ? current : firstAvailable));
    if (showAdd && unjoinedSshAliases.length > 0) setAddMode((mode) => (mode === 'manual' ? 'ssh' : mode));
  }, [showAdd, sshAliases, unjoinedSshAliases]);

  const createRelay = async () => {
    const label = relayLabel.trim();
    if (!label || creating) return;
    setRelayError('');
    setCreating(true);
    try {
      const host = await api.addHost(label);
      setJoined({ label: host.label, token: host.token });
      setRelayLabel('');
      await onChanged();
    } catch (e) {
      if (e instanceof AuthError) onError(e);
      else setRelayError(e instanceof Error ? e.message : String(e));
    } finally {
      setCreating(false);
    }
  };

  const connectSsh = async (targetAlias?: string, customLabel?: string) => {
    const alias = (targetAlias ?? sshAlias).trim();
    if (!alias || sshBusy) return;
    setSshDiagnostic(null);
    setCopiedRemediation(false);
    setSshBusyAlias(alias);
    try {
      await api.addSshHost(alias, customLabel?.trim() || undefined);
      setSshLabel('');
      setSshDiagnostic(null);
      setShowAdd(false);
      await onChanged();
    } catch (e) {
      if (e instanceof AuthError) {
        onError(e);
      } else if (e instanceof ApiError) {
        const remediation = typeof e.details?.remediationCommand === 'string'
          ? e.details.remediationCommand
          : undefined;
        setSshDiagnostic({ alias, message: e.message, remediationCommand: remediation });
      } else {
        setSshDiagnostic({ alias, message: e instanceof Error ? e.message : String(e) });
      }
    } finally {
      setSshBusyAlias(null);
    }
  };

  const retry = async (host: HostInfo) => {
    setBusy(host.id);
    try {
      await api.reconnectHost(host.id);
    } catch (e) {
      if (e instanceof AuthError) onError(e);
    } finally {
      await onChanged();
      setBusy(null);
    }
  };

  const remove = async (host: HostInfo) => {
    setRemoving(null);
    setBusy(host.id);
    try {
      await api.removeHost(host.id);
      await onChanged();
    } catch (e) {
      onError(e);
    } finally {
      setBusy(null);
    }
  };

  return (
    <>
    <SettingsSection title={t('hosts.machines')} hint={t('hosts.hint')} className="hosts-settings">
        <div className="panel-list">
          {/* The hub's own machine reads here too: its usage is one click away like the rest. */}
          <div className="panel-row single host-row">
            <div className="panel-row-main">
              <div className="panel-row-title">
                <StatusDot status="online" /> {t('hosts.local')}
              </div>
              <div className="panel-row-meta">
                <span>{t('hosts.localHint')}</span>
              </div>
            </div>
            <MachineToday today={todays.get('local') ?? null} onOpen={() => onOpenUsage(null)} />
          </div>
          {hosts.map((h) => (
            <div key={h.id} className="panel-row single host-row">
              <div className="panel-row-main">
                <div className="panel-row-title">
                  <StatusDot status={busy === h.id ? 'connecting' : h.status} /> {h.label}
                </div>
                <div className="panel-row-meta">
                  <span className="host-target">{h.sshAlias ? `${t('hosts.sshBadge')} · ${h.sshAlias}` : h.target}</span>
                  <span>{hostStatus(busy === h.id ? 'connecting' : h.status)}</span>
                  {h.version && <span>{t('hosts.version', h.version)}</span>}
                </div>
                {h.status === 'offline' && busy !== h.id && (
                  <p className="host-problem">
                    {hostProblem(h.code, h.error)}
                  </p>
                )}
              </div>
              <MachineToday today={todays.get(h.id) ?? null} onOpen={() => onOpenUsage(h.id)} />
              {h.status !== 'online' && (
                <button className="text-btn" disabled={busy !== null} onClick={() => void retry(h)}>
                  {t('common.retry')}
                </button>
              )}
              <button className="text-btn danger" disabled={busy !== null} onClick={() => setRemoving(h)}>
                {t('hosts.remove')}
              </button>
            </div>
          ))}

          {unjoinedSshAliases.length > 0 && (
            <div className="host-discovered-section">
              <div className="host-discovered-header">
                <span className="host-discovered-title">{t('hosts.sshDiscovered')}</span>
                {unjoinedSshAliases.length > DISCOVERED_PREVIEW_LIMIT && (
                  <input
                    className="host-discovered-filter"
                    value={sshFilter}
                    onChange={(e) => setSshFilter(e.target.value)}
                    placeholder={t('hosts.sshFilterPlaceholder')}
                    aria-label={t('hosts.sshFilterPlaceholder')}
                  />
                )}
              </div>
              {visibleDiscoveredSsh.map((alias) => {
                const isConnecting = sshBusyAlias === alias;
                const diag = sshDiagnostic?.alias === alias ? sshDiagnostic : null;
                return (
                  <div key={alias} className="host-discovered-item">
                    <div className="panel-row single host-row host-discovered-row">
                      <div className="panel-row-main">
                        <div className="panel-row-title">
                          <IconServer size={15} /> {alias}
                        </div>
                        <div className="panel-row-meta">
                          <span className="host-target">{t('hosts.sshBadge')} · ~/.ssh/config</span>
                        </div>
                      </div>
                      <button
                        type="button"
                        className="text-btn"
                        disabled={sshBusy || busy !== null}
                        onClick={() => void connectSsh(alias)}
                      >
                        {isConnecting ? t('hosts.sshConnecting') : t('hosts.sshConnectAction')}
                      </button>
                    </div>
                    {diag && (
                      diag.remediationCommand ? (
                        <div className="host-ssh-remediate" role="alert">
                          <p className="host-ssh-remediate-title">{t('hosts.sshRemediateTitle')}</p>
                          <p className="host-ssh-remediate-msg">{diag.message}</p>
                          <p className="host-ssh-remediate-hint">{t('hosts.sshRemediateHint')}</p>
                          <div className="host-ssh-remediate-cmd">
                            <pre className="host-join-lines">{diag.remediationCommand}</pre>
                            <button
                              type="button"
                              className="ghost"
                              onClick={() => void copyText(diag.remediationCommand!).then((ok) => setCopiedRemediation(ok))}
                            >
                              <IconCopy size={15} />{copiedRemediation ? t('common.copied') : t('common.copy')}
                            </button>
                          </div>
                        </div>
                      ) : (
                        <p className="panel-error host-failure" role="alert">{diag.message}</p>
                      )
                    )}
                  </div>
                );
              })}
              {!sshFilter.trim() && filteredSshAliases.length > DISCOVERED_PREVIEW_LIMIT && (
                <button
                  type="button"
                  className="text-btn host-discovered-toggle"
                  onClick={() => setShowAllDiscovered((v) => !v)}
                >
                  {showAllDiscovered ? t('hosts.sshShowLess') : t('hosts.sshShowAll', filteredSshAliases.length)}
                </button>
              )}
            </div>
          )}

          <button className="settings-add-row" aria-expanded={showAdd} onClick={() => setShowAdd(value => !value)}><IconPlus size={17} />{t('hosts.add')}</button>
          {showAdd && joined && <JoinSettings label={joined.label} token={joined.token} onDone={() => { setJoined(null); setShowAdd(false); }} />}
          {showAdd && !joined && (
            <div className="host-add-panel">
              <div className="host-add-modes" role="tablist" aria-label={t('hosts.addMode')}>
                <button
                  type="button"
                  role="tab"
                  aria-selected={addMode === 'ssh'}
                  className={`host-mode-tab${addMode === 'ssh' ? ' active' : ''}`}
                  onClick={() => { setAddMode('ssh'); setRelayError(''); }}
                >
                  {t('hosts.modeSsh')}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={addMode === 'manual'}
                  className={`host-mode-tab${addMode === 'manual' ? ' active' : ''}`}
                  onClick={() => { setAddMode('manual'); setSshDiagnostic(null); }}
                >
                  {t('hosts.modeManual')}
                </button>
              </div>
              {addMode === 'ssh' ? (
                <>
                  {sshAliases.length === 0 ? (
                    <p className="host-foot">{t('hosts.sshAliasEmpty')}</p>
                  ) : (
                    <form
                      className="host-add host-add-ssh"
                      onSubmit={(e) => {
                        e.preventDefault();
                        void connectSsh(sshAlias, sshLabel);
                      }}
                    >
                      <select
                        className="host-ssh-select"
                        aria-label={t('hosts.sshAliasLabel')}
                        value={sshAlias}
                        disabled={sshBusy}
                        onChange={(e) => {
                          setSshAlias(e.target.value);
                          setSshDiagnostic(null);
                        }}
                      >
                        {sshAliases.map((alias) => {
                          const alreadyAdded = connectedSshAliases.has(alias);
                          return (
                            <option key={alias} value={alias} disabled={alreadyAdded}>
                              {alreadyAdded ? t('hosts.sshAliasAdded', alias) : alias}
                            </option>
                          );
                        })}
                      </select>
                      <label className="panel-search host-add-field host-add-name">
                        <IconServer size={16} />
                        <input
                          value={sshLabel}
                          onChange={(e) => setSshLabel(e.target.value)}
                          placeholder={t('hosts.sshLabelPlaceholder')}
                          aria-label={t('hosts.sshLabelPlaceholder')}
                          maxLength={60}
                          disabled={sshBusy}
                        />
                      </label>
                      <button
                        type="submit"
                        className="primary"
                        disabled={!sshAlias || connectedSshAliases.has(sshAlias) || sshBusy}
                      >
                        {sshBusy ? t('hosts.sshConnecting') : t('hosts.sshConnect')}
                      </button>
                    </form>
                  )}
                  {sshDiagnostic && !visibleDiscoveredSsh.includes(sshDiagnostic.alias) && (
                    sshDiagnostic.remediationCommand ? (
                      <div className="host-ssh-remediate" role="alert">
                        <p className="host-ssh-remediate-title">{t('hosts.sshRemediateTitle')}</p>
                        <p className="host-ssh-remediate-msg">{sshDiagnostic.message}</p>
                        <p className="host-ssh-remediate-hint">{t('hosts.sshRemediateHint')}</p>
                        <div className="host-ssh-remediate-cmd">
                          <pre className="host-join-lines">{sshDiagnostic.remediationCommand}</pre>
                          <button
                            type="button"
                            className="ghost"
                            onClick={() => void copyText(sshDiagnostic.remediationCommand!).then((ok) => setCopiedRemediation(ok))}
                          >
                            <IconCopy size={15} />{copiedRemediation ? t('common.copied') : t('common.copy')}
                          </button>
                        </div>
                      </div>
                    ) : (
                      <p className="panel-error host-failure" role="alert">{sshDiagnostic.message}</p>
                    )
                  )}
                  <p className="host-foot">{t('hosts.sshFoot')}</p>
                </>
              ) : (
                <>
                  <form
                    className="host-add"
                    onSubmit={(e) => {
                      e.preventDefault();
                      void createRelay();
                    }}
                  >
                    <label className="panel-search host-add-field host-add-name">
                      <IconServer size={16} />
                      <input
                        value={relayLabel}
                        onChange={(e) => setRelayLabel(e.target.value)}
                        placeholder={t('hosts.relayName')}
                        aria-label={t('hosts.relayName')}
                        maxLength={60}
                        disabled={creating}
                      />
                    </label>
                    <button type="submit" className="primary" disabled={!relayLabel.trim() || creating}>
                      {creating ? t('hosts.relayCreating') : t('hosts.relayCreate')}
                    </button>
                  </form>
                  {relayError && <p className="panel-error host-failure" role="alert">{relayError}</p>}
                  <p className="host-foot">{t('hosts.foot')}</p>
                </>
              )}
            </div>
          )}
        </div>
    </SettingsSection>
    {removing && (
      <Dialog
        title={t('hosts.removeTitle', removing.label)}
        message={t('hosts.removeMessage')}
        confirmLabel={t('hosts.remove')}
        danger
        onCancel={() => setRemoving(null)}
        onConfirm={() => void remove(removing)}
      />
    )}
    </>
  );
}
