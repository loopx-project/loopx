import { runningThreadCount, serveLifecycle } from './workbench-lifecycle.js';
import { once } from 'node:events';
import { dirname, delimiter } from 'node:path';
import { isWorkbenchDependency } from './adapters/session-location.js';
import { fileURLToPath } from 'node:url';
import type { Server } from 'node:http';
import { coreUrl } from './adapters/loopx/proxy.js';
import { personalServer } from './personal.js';
import { PushService } from './push.js';
import { FeishuChat, FEISHU_PROFILE } from './feishu-chat.js';
import { createCoreLarkLeaseProvider, LarkAppLeaseRegistry, readLarkIdentity } from './lark/index.js';
import { CoordinationManager, coordinationServer } from './coordination.js';
import { adoptLegacyEnv, loadConfig, loadDotEnv } from './config.js';
import { ExtensionHost } from './extension-host.js';
import { loadCatalog } from './extensions.js';
import { AUTOTITLE_ID, AutoTitle } from './autotitle.js';
import { loadSupportedExternalCatalog } from './external-extensions.js';
import { Desktop, parseDesktopSetting } from './desktop.js';
import { createHttpServer, listenPrivate, normalizePreviewOrigins, socketHeld } from './http.js';
import { LinkTokens } from './link-tokens.js';
import { createOwnerCardUrlSigner } from './card-auth.js';
import { HostRegistry } from './hosts.js';
import { RelayClient } from './relay-client.js';
import { AgentRegistry, defaultInstances } from './agents.js';
import { AttachmentStore } from './attachments.js';
import { LocalSessions } from './local-sessions.js';
import { SessionEnricher } from './session-enrich.js';
import { MachineUsageMeter } from './machine-usage.js';
import { claudeConfigDirs, codexHomes, transcriptHome } from './adapters/transcript-usage.js';
import { sessionStoreKey } from './adapters/types.js';
import { closeSharedCoreOarHostClients } from './adapters/oar-core.js';
import { Scheduler } from './scheduler.js';
import { Store } from './store.js';
import { TerminalManager } from './terminals.js';
import { ThreadManager } from './threads.js';
import { currentWorkbenchRoots, workbenchCandidates } from './adapters/loopx/core.js';
import { cliFromEnv } from './adapters/loopx/status.js';
import { Workdirs } from './workdirs.js';
import { BorrowingService } from './borrowing.js';
import { borrowingServer } from './borrowing-server.js';
import { StewardLedgerService, stewardServer } from './steward-ledger.js';
import { parseMainWakeEnvEnabled } from './steward-main-wake.js';
import { VoiceService } from './voice-service.js';
import { displayForDesktop, PersonalBrowser } from './personal-browser.js';
import { WorkerReports } from './worker-reports.js';
import { LarkEvents } from './channels/lark-events.js';
import { LoopxService } from './adapters/loopx/service.js';
import { schedulePostListenWarmup, type PostListenWarmupHandle } from './startup-warmup.js';
import { ProductLoopsService } from './product-loops.js';
import { GoalSurfaceGenerator } from './goal-surface-generator.js';
import { closeSync, existsSync, rmSync, writeSync } from 'node:fs';
import { join } from 'node:path';

export const VERSION = '0.1.0';

async function main(): Promise<void> {
  adoptLegacyEnv();
  loadDotEnv();
  adoptLegacyEnv();
  if (process.env.LOOPX_WORKBENCH_LOOPX_STATUS_URL || process.env.LOOCHAT_LOOPX_STATUS_URL) {
    console.warn('LOOPX_WORKBENCH_LOOPX_STATUS_URL is deprecated and ignored. Set LOOPX_WORKBENCH_LOOPX_CORE_URL for all Core routes.');
  }
  // Launch authority belongs to this daemon, never to agent/tool children.
  const lifecycleSocket = process.env.LOOPX_WORKBENCH_LIFECYCLE_SOCKET ?? process.env.LOOCHAT_LIFECYCLE_SOCKET;
  delete process.env.LOOPX_WORKBENCH_LIFECYCLE_SOCKET;
  delete process.env.LOOCHAT_LIFECYCLE_SOCKET;
  // npm adds server dependency bins to PATH; they must not replace the user's native agents.
  process.env.PATH = (process.env.PATH ?? '').split(delimiter).filter(directory => !isWorkbenchDependency(directory)).join(delimiter);
  const config = loadConfig();

  // Empty LOOPX_WORKBENCH_WORKDIRS means "only the directory the daemon was started in".
  const workdirs = config.workdirs.length > 0 ? config.workdirs : [process.cwd()];

  // Agent instances come from agents.json (or the built-in defaults): one adapter each, so the
  // same protocol can back several accounts or CLIs.
  const registry = AgentRegistry.fromEnv({
    dataDir: config.dataDir,
    env: process.env,
    defaults: defaultInstances({
      claudeCommand: config.claudeCommand,
      piCommand: config.piCommand,
      agyCommand: config.agyCommand,
      traexCommand: config.traexCommand,
      codexCommand: config.codexCommand,
      dshCommand: config.dshCommand,
    }),
  });
  const adapters = registry.adapters;

  // A live hub is marked by its collaboration socket, the first thing it binds. Probing before
  // anything is written keeps a second daemon from starting beside the first: recovery would end
  // turns the first one is still streaming, and the log would hold events after their turn's
  // ending. Seen once when two daemons overlapped; the view then showed a working box that never
  // stopped counting.
  const coordinationPath = join(config.dataDir, 'coordination', 'calli.sock');
  if (await socketHeld(coordinationPath)) throw new Error('another daemon is already serving this data directory; not starting a second one');

  // A data directory with no database yet is a fresh machine; anything else may hold the person's choices.
  const freshData = !existsSync(join(config.dataDir, 'hub.db'));
  const store = new Store(config.dataDir);
  // The two subsystems that read what the agents on this machine have been doing: the sessions
  // they already have (listed for the thread list, imported on a click) and the tokens their
  // transcripts gained (the machine's usage). Neither scans on a request's say-so alone, and
  // neither runs on a hub that owns no agent file of its own (an inline LOOPX_WORKBENCH_AGENTS_JSON list is
  // a test or script machine, not the person's) or with LOOPX_WORKBENCH_LOCAL_SCAN=off: the machine behind
  // a throwaway hub is not ours to read.
  const localScan = registry.ownsFile && process.env.LOOPX_WORKBENCH_LOCAL_SCAN !== 'off' && process.env.LOOCHAT_LOCAL_SCAN !== 'off';
  const localSessions: LocalSessions = new LocalSessions({
    adapters,
    workdirs: () => manager.allowedWorkdirs,
    hidden: () => config.hiddenSessionDirs,
    importedSessions: () => store.agentSessionOwners(),
    coreManagedSessions: () => loopx.coreManagedUpstreamIds(),
    instances: () => registry.list().map((instance) => ({ id: instance.id, hidden: !!instance.hidden, store: sessionStoreKey(instance) })),
    enricher: new SessionEnricher({
      bindings: () => loopx.lookup().bindings(),
      managedUpstreamIds: () => loopx.coreManagedUpstreamIds(),
      goal: (goalId) => loopx.lookup().goal(goalId),
    }),
    listAll: () => manager.generalSettings().autoImportLocal,
    onScanned: (): Promise<void> => loopx.syncSoon(() => localSessions.all()),
  }, { enabled: localScan });
  const machineUsage = localScan ? new MachineUsageMeter({
    db: store.db,
    sources: () => {
      const instances = registry.list();
      return {
        claudeDirs: claudeConfigDirs(transcriptHome(), instances.filter((i) => i.adapter === 'claude').map((i) => i.env ?? {})),
        codexHomes: codexHomes(instances.filter((i) => i.adapter === 'codex' || i.adapter === 'traex').map((i) => i.env ?? {})),
      };
    },
    launchers: () => store.agentSessionOwners(),
  }) : null;
  // Directories added from the page are kept next to the hub's data; threads in no project work in
  // a scratch area there too.
  let discoverRoots: ReturnType<typeof currentWorkbenchRoots> | undefined;
  if (process.argv[2] === '--discover-workdirs') {
    const checkout = process.argv[3];
    if (!checkout) throw new Error('--discover-workdirs requires a checkout directory');
    if (!config.workdirs.length) {
      const candidates = (process.env.LOOPX_GOAL_WORKSPACES ?? '').split(',').filter(Boolean);
      discoverRoots = currentWorkbenchRoots(await workbenchCandidates(cliFromEnv(), checkout, candidates));
    }
  } else if (process.env.LOOPX_WORKBENCH_WORKDIR_DISCOVERY ?? process.env.LOOCHAT_WORKDIR_DISCOVERY) {
    discoverRoots = currentWorkbenchRoots(JSON.parse((process.env.LOOPX_WORKBENCH_WORKDIR_DISCOVERY ?? process.env.LOOCHAT_WORKDIR_DISCOVERY)!));
  }
  const dirs = new Workdirs(discoverRoots ? [] : workdirs, join(config.dataDir, 'workdirs.json'), join(config.dataDir, 'scratch'), discoverRoots);
  const manager = new ThreadManager(store, adapters, dirs, new AttachmentStore(config.dataDir), () => registry.list().map((item) => {
    const activeLogin = registry.activeLogin(item.id);
    return activeLogin ? { ...item, activeLogin } : item;
  }));
  // The session list scans once here and then only when a request finds it stale; the meter keeps
  // its own timer, files only. Stopped in shutdown with everything else.
  // LoopX Goal conversations: bindings, original Controller admission and Goal context.
  const loopx = new LoopxService({ dataDir: config.dataDir, adapters, dirs });
  loopx.attach(manager);
  manager.loopx = loopx;
  manager.sessionIndex = (sessionId) => localSessions.find(sessionId);
  manager.hiddenSessionDirs = config.hiddenSessionDirs;
  const stitchLoops = new ProductLoopsService({
    store, bindings: loopx.bindings,
    manager,
    adapters,
    dataDir: config.dataDir,
  });
  stitchLoops.start();
  const generator = new GoalSurfaceGenerator({ loops: stitchLoops, manager, store, bindings: loopx.bindings });
  const goalDetailLoader = (goalId: string) => loopx.goalSurfaceDetail(goalId);
  const interruptedTurns = manager.recoverInterrupted();
  manager.personal.proactive.recover();
  // Started after recovery: turns a restart cut off are not news from a Worker.
  const workerReports = new WorkerReports(manager);
  workerReports.start();
  // The push subscribes first, so it hears an event before the chat answers it, and stands back
  // for whatever turn the chat itself announces. Should the chat then fail to deliver, the push says it.
  const larkLeases = new LarkAppLeaseRegistry();
  larkLeases.registerProvider('core-lark-bridge', createCoreLarkLeaseProvider({
    coreUrl: () => loopx.coreEndpoint,
    timeoutMs: 1_500,
    resolveProfileAppId: async profile => (await readLarkIdentity({ profile, timeoutMs: 2_000 })).appId,
  }));
  // Both delivery channels address the owner directly; their links can carry a ticket scoped to
  // ordinary Workbench routes. Feishu chat still opts in only for a confirmed owner p2p target.
  const signOwnerCardUrl = config.token ? createOwnerCardUrlSigner(config.token) : undefined;
  const push = new PushService(store, manager, {
    chatRecipient: event => feishu.coveringRecipient(event),
    signOwnerUrl: signOwnerCardUrl,
  });
  const feishu = new FeishuChat(store, manager, {
    onCarryFailed: event => push.coverFailed(event),
    signOwnerUrl: signOwnerCardUrl,
  });
  larkLeases.registerProvider('workbench-feishu-chat', async () => {
    if (!feishu.getSettings().enabled) return [];
    const identity = await readLarkIdentity({ profile: FEISHU_PROFILE, timeoutMs: 2_000 });
    return [{
      owner: 'workbench-feishu-chat',
      profile: FEISHU_PROFILE,
      appId: identity.appId,
      identity: 'bot' as const,
      eventKeys: ['im.message.receive_v1', 'card.action.trigger'],
      state: 'active' as const,
    }];
  });
  void feishu.configure();
  const personalPath = join(config.dataDir, 'personal', 'calli.sock');
  manager.personal.socket = personalPath;
  const personal = personalServer(manager.personal);
  if (!await listenPrivate(personal, personalPath)) throw new Error('Personal socket is already in use');
  // The personal directory mirrors the plan page's todos as files; reconcile once at startup.
  manager.personal.syncMirror();
  // Scheduled tasks tick on their own, on the machine where their threads live.
  const scheduler = new Scheduler(store, manager, adapters, push);
  const coordination = new CoordinationManager(store, manager, coordinationPath, {
    exchangeRoot: '/tmp/loopx-workbench-exchange',
    resultDir: join(config.dataDir, 'coordination', 'files'),
  });
  const collaborationServer = coordinationServer(coordination);
  if (!await listenPrivate(collaborationServer, coordinationPath)) throw new Error('Collaboration socket is already in use');
  const toolsPath = join(config.dataDir, 'tools', 'calli.sock');
  const borrowing = new BorrowingService(store, manager, adapters, config.dataDir, toolsPath);
  const toolsServer = borrowingServer(borrowing);
  if (!await listenPrivate(toolsServer, toolsPath)) throw new Error('Tool socket is already in use');
  const stewardLedger = new StewardLedgerService({
    store,
    manager,
    localSessions,
    adapters,
    loopx,
    coreUrl: loopx.coreEndpoint,
    dataDir: config.dataDir,
    wakeEnabled: parseMainWakeEnvEnabled(process.env),
    feishuBridge: feishu,
  });
  const stewardSocketServer = stewardServer(stewardLedger);
  if (!await listenPrivate(stewardSocketServer, stewardLedger.socketPath)) throw new Error('Steward socket is already in use');
  manager.mainConversationEnv = (threadId) => stewardLedger.mainConversationEnvironment(threadId);
  // Queue and reconcile any human queries interrupted by the daemon restart so every query receives a closing reply.
  stewardLedger.replyRecovery.enqueueInterrupted(interruptedTurns);
  void stewardLedger.replyRecovery.reconcilePending().catch((err) => {
    console.warn(`[steward-reply-recovery] startup reconcile failed: ${err instanceof Error ? err.message : String(err)}`);
  });
  // Extensions start after recovery, scheduling and collaboration, and before anything is served,
  // so the first thing they hear is a machine that is ready.
  const extensions = new ExtensionHost({
    store: store.extensions,
    source: manager,
    catalog: loadCatalog(),
    externalDir: join(config.dataDir, 'extensions'),
    externalCatalog: loadSupportedExternalCatalog(),
    adapters,
    turnStart: (threadId, turnId) => store.listEventsOfType(threadId, 'turn.started').find((e) => e.turnId === turnId),
  });
  // 自动取名 has a daemon side: it hears turns end and asks the chosen agent for a title.
  const autotitleManifest = extensions.builtin(AUTOTITLE_ID);
  const autotitle = autotitleManifest ? new AutoTitle(autotitleManifest, manager, store, extensions) : undefined;
  if (autotitle) extensions.register(autotitle);
  // 看板 and 自动取名 come installed; an uninstall is kept, so each is installed once per machine.
  // 自动取名 asks agents by itself, so only a fresh machine (a data directory without a database) gets it:
  // an older database without its record may be the person's own uninstall, even an otherwise empty one.
  const seeded = store.hubSetting<string[]>('extensions.defaults', []);
  const nowSeeded = extensions.installDefaults(['board', AUTOTITLE_ID], seeded, { fresh: freshData, freshOnly: [AUTOTITLE_ID] });
  if (nowSeeded.length !== seeded.length) store.saveHubSetting('extensions.defaults', nowSeeded);
  extensions.start();
  const voice = new VoiceService({ adapters, extensions, manager });
  voice.start();
  // The board's consent to ask agents for a progress line; checked per turn, so switching it off takes effect at once.
  manager.progressWanted = () => extensions.list().some((s) => s.enabled && s.granted.includes('progress.report'));
  // The desktop a VNC server on this machine shows, if any; looked for when a page asks.
  const desktop = new Desktop({ targets: parseDesktopSetting(config.desktopVnc) });
  // The person's own browser, shown on that desktop; started only when someone asks for it.
  if (config.browserDisplay !== 'off') {
    borrowing.browser = new PersonalBrowser({
      profileDir: config.browserProfile,
      display: async () => config.browserDisplay ?? displayForDesktop(await desktop.find()) ?? (process.env.DISPLAY || undefined),
    });
  }
  const terminals = new TerminalManager({ workdirs: () => dirs.all(), shell: config.termShell ?? undefined });
  // Other machines connect out to this hub through their relay clients.
  const hosts = new HostRegistry({ file: join(config.dataDir, 'hosts.json') });
  // Collaboration can then run members on the machines the hub reaches.
  coordination.hosts = hosts;
  // Catch-up runs need all thread-scoped sockets and runtime services to be ready.
  scheduler.start();
  manager.lark.start();
  const larkEvents = new LarkEvents(manager.lark, { leaseRegistry: larkLeases });
  larkEvents.start();
  // Previews are served on a port of their own: the iframe needs an origin separate from the app
  // (see preview.ts). One port past the app's is the default; LOOPX_WORKBENCH_PREVIEW_PORT picks another.
  const previewPort = Number(process.env.LOOPX_WORKBENCH_PREVIEW_PORT ?? process.env.LOOCHAT_PREVIEW_PORT) || config.port + 1;
  const previewAllowedOrigins = normalizePreviewOrigins(
    process.env.LOOPX_WORKBENCH_PREVIEW_ORIGINS ?? process.env.LOOCHAT_PREVIEW_ORIGINS,
  );
  // Login links (wl_… tokens) live with the rest of this daemon's state, so they survive a restart.
  const linkTokens = new LinkTokens(config.dataDir);
  await linkTokens.load();
  const server = createHttpServer({ manager, loopx, loops: stitchLoops, generator, goalDetailLoader, push, feishu, larkLeases, registry, terminals, desktop, hosts, scheduler, extensions, voice, autotitle, localSessions, stewardLedger, machineUsage: machineUsage ?? undefined, linkTokens, token: config.token, webDir: config.webDir, version: VERSION, previewPort, previewAllowedOrigins });
  // Same requests, other origin: preview frames load from here so their pages cannot reach the
  // app, while their own CSS and scripts load same-origin. Without the port, previews say so.
  const preview = createHttpServer({ manager, registry, terminals, hosts, scheduler, extensions, token: config.token, webDir: null, version: VERSION, previewPort, coreUrl: loopx.coreEndpoint });
  preview.on('error', (err: NodeJS.ErrnoException) => {
    console.warn(`warning: preview port ${previewPort} unavailable (${err.code}); previews disabled`);
  });
  preview.listen(previewPort, config.host, () => console.log(`previews on http://${config.host}:${previewPort}`));
  // The same API on a socket only this user can open: how a hub on another machine reaches this one.
  const local = config.socket ? createHttpServer({ manager, loopx, loops: stitchLoops, generator, goalDetailLoader, push, feishu, larkLeases, registry, terminals, desktop, scheduler, extensions, voice, autotitle, localSessions, stewardLedger, machineUsage: machineUsage ?? undefined, trusted: true, token: config.token, webDir: null, version: VERSION }) : null;
  let ownsSocket = false;
  if (local && config.socket) {
    listenPrivate(local, config.socket)
      .then((ok) => {
        ownsSocket = ok;
        console.log(ok ? `socket: ${config.socket}` : `socket: ${config.socket} belongs to another daemon, not listening on it`);
      })
      .catch((err) => console.warn(`warning: could not listen on ${config.socket}: ${err instanceof Error ? err.message : err}`));
  }

  // A hub elsewhere this machine joined: connect out to it and answer its requests from the socket above.
  let relay: RelayClient | null = null;
  if (config.hub && !config.socket) console.warn('warning: LOOPX_WORKBENCH_HUB_URL is set but LOOPX_WORKBENCH_SOCKET is off; not joining the hub');
  else if (config.hub && config.socket) {
    relay = new RelayClient({ hubUrl: config.hub.url, token: config.hub.token, socket: config.socket, version: VERSION });
    relay.start();
    console.log(`hub: connecting out to ${new URL(config.hub.url).origin}`);
  }

  let postListenWarmup: PostListenWarmupHandle | null = null;
  server.listen(config.port, config.host, () => {
    if (process.argv.includes('--ready-fd=3')) {
      writeSync(3, 'ready\n');
      closeSync(3);
    }
    console.log(`loopx-workbench daemon ${VERSION} listening on http://${config.host}:${config.port}`);
    console.log(`workdirs: ${dirs.roots().join(', ')}`);
    if (config.host === '0.0.0.0' || config.host === '::') {
      console.warn('warning: listening on all interfaces. Bind to the VPN address instead.');
    }
    // Kick off local transcript scanning, CLI/account auto-join, model probing, and usage metering
    // only after the HTTP server is accepting requests so the first browser load responds immediately.
    void manager.restoreGoalWakes().catch(() => console.warn('Could not restore native goal timers'));
    postListenWarmup = schedulePostListenWarmup({
      startLocalSessions: () => localSessions.start(),
      startAutoJoin: () => registry.startAutoJoin(),
      startMachineUsage: machineUsage ? () => machineUsage.start() : undefined,
      adapters: adapters.values(),
      onModelError: (id, err) => console.error(`[${id}] could not read the model list: ${err instanceof Error ? err.message : err}`),
    });
  });

  // Logs written before tool snapshots were collapsed keep one row per streamed fragment; the
  // rewrite is pure deletion and safe beside live turns, but slow on old data, so it runs here,
  // after the hub is up. File space comes back when scripts/compact-hub-db.sh vacuums.
  setTimeout(() => {
    try {
      const began = Date.now();
      store.collapseStoredToolOutputs();
      if (Date.now() - began > 1000) console.log(`tool snapshot collapse finished in ${Math.round((Date.now() - began) / 1000)}s`);
    } catch (err) {
      console.warn(`warning: tool snapshot collapse failed: ${err instanceof Error ? err.message : err}`);
    }
  }, 3000).unref();

  let lifecycle: Server | undefined;
  const shutdown = async (signal: string) => {
    console.log(`${signal} received, shutting down`);
    server.close();
    preview.close();
    local?.close();
    // Open event streams keep the server from closing by itself; the socket goes now, so a hub
    // that looks does not take a stopped daemon for a running one.
    if (ownsSocket && config.socket) rmSync(config.socket, { force: true });
    hosts.dispose();
    relay?.stop();
    scheduler.dispose();
    stitchLoops.stop();
    push.dispose();
    feishu.dispose();
    await voice.dispose();
    extensions.dispose();
    coordination.dispose();
    collaborationServer.close();
    rmSync(coordinationPath, { force: true });
    await borrowing.dispose();
    toolsServer.close();
    rmSync(toolsPath, { force: true });
    stewardSocketServer.close();
    stewardLedger.dispose();
    personal.close();
    rmSync(personalPath, { force: true });
    postListenWarmup?.dispose();
    registry.dispose();
    localSessions.stop();
    machineUsage?.stop();
    workerReports.stop();
    await larkEvents.dispose();
    await manager.shutdown();
    closeSharedCoreOarHostClients();
    await manager.personal.proactive.flush();
    terminals.dispose();
    desktop.dispose();
    store.close();
    lifecycle?.close();
    process.exit(0);
  };
  process.on('SIGINT', () => void shutdown('SIGINT'));
  process.on('SIGTERM', () => void shutdown('SIGTERM'));
  if (lifecycleSocket) {
    if (!server.listening) await once(server, 'listening');
    const host = config.host === '0.0.0.0' || config.host === '::' ? '127.0.0.1' : config.host;
    const url = `http://${host.includes(':') ? `[${host}]` : host}:${config.port}`;
    lifecycle = await serveLifecycle(lifecycleSocket, {
      url, appDir: dirname(dirname(dirname(dirname(fileURLToPath(import.meta.url))))),
      dataDir: config.dataDir, coreUrl: coreUrl().toString(),
      running: () => runningThreadCount(manager, loopx.handoffs),
      loginLink: async () => `${url}/#token=${(await linkTokens.issue()).token}`,
      shutdown: () => shutdown('workbench stop'),
    });
  }
}

main().catch((err) => {
  console.error(err instanceof Error ? err.message : err);
  process.exit(1);
});
