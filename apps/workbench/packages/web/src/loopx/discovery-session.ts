import type { Api } from '../api';
import { discoveryIsRunning, type LoopDiscoveryStatus } from './discovery';

export interface DiscoveryView {
  status: LoopDiscoveryStatus | null;
  expanded: boolean;
  busy: boolean;
  error: string | null;
  dismissed: ReadonlySet<string>;
}

export class LoopDiscoverySession {
  view: DiscoveryView = { status: null, expanded: false, busy: false, error: null, dismissed: new Set() };
  private request: AbortController | null = null;
  private lifetime = new AbortController();
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(private api: Pick<Api, 'loopDiscovery' | 'discoverLoops' | 'dismissLoopCandidate'>, private cwd: string, private changed: (view: DiscoveryView) => void) {}

  private update(patch: Partial<DiscoveryView>) {
    if (this.lifetime.signal.aborted) return;
    this.view = { ...this.view, ...patch };
    this.changed(this.view);
  }

  initialize() { void this.load(false); }

  open(force = false) {
    if (this.lifetime.signal.aborted) return;
    if (this.view.expanded && this.view.busy) return;
    this.update({ expanded: true });
    void this.load(true, force);
  }

  private async load(start: boolean, force = false) {
    if (this.lifetime.signal.aborted) return;
    clearTimeout(this.timer);
    this.request?.abort();
    const controller = new AbortController();
    this.request = controller;
    this.update({ busy: true, error: null, ...(start && force ? { status: null } : {}) });
    try {
      const status = start
        ? await this.api.discoverLoops({ cwd: this.cwd, force }, controller.signal)
        : await this.api.loopDiscovery(this.cwd, controller.signal);
      if (controller.signal.aborted || this.lifetime.signal.aborted) return;
      this.update({ status, busy: false });
      if (this.view.expanded && discoveryIsRunning(status)) this.timer = setTimeout(() => void this.load(false), 800);
    } catch (error) {
      if (!controller.signal.aborted) this.update({ busy: false, error: error instanceof Error ? error.message : String(error) });
    }
  }

  /** After a loop was created from a candidate: the daemon hides candidates that now have a Goal, so the view is read again. */
  refresh() { if (this.view.expanded) void this.load(false); }

  async dismiss(id: string) {
    if (this.view.dismissed.has(id) || this.lifetime.signal.aborted) return;
    this.update({ dismissed: new Set([...this.view.dismissed, id]), error: null });
    try { await this.api.dismissLoopCandidate(id, this.lifetime.signal); }
    catch (error) {
      const dismissed = new Set(this.view.dismissed);
      dismissed.delete(id);
      this.update({ dismissed, error: error instanceof Error ? error.message : String(error) });
    }
  }

  dispose() {
    this.lifetime.abort();
    this.request?.abort();
    clearTimeout(this.timer);
  }
}
