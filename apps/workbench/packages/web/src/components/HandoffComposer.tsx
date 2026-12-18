import { useEffect, useMemo, useRef, useState } from 'react';
import type { AgentInfo, Api, ModelOption, OutgoingImage, Thread } from '../api';
import type { ReferenceAction } from '../context-references';
import type { ReferenceSource } from './ContextReferences';
import type { NoteSource } from '../timeline';
import { Composer, type DraftNote } from './Composer';
import { AgentPicker, ModelPicker, WorkspacePicker, effortsForModel, imagesBlocked, imagesNote, speedsForModel, type DiscoveredAccount } from './Pickers';
import { AgentMark, IconClose, IconFork, IconHandover } from './icons';
import { t } from '../i18n';
import { createModelCatalogLoader, type ModelCatalogLoader } from '../handoff-models';
import './fork-subchat.css';

export interface HandoffChoice {
  agent: string;
  model: string | null;
  effort: string | null;
  speed: string | null;
  firstMessage: string;
  images: OutgoingImage[];
  references: string[];
  worktree: boolean;
  background?: boolean;
  lightweight: boolean;
  continueFromSource: boolean;
  forkKind: 'fork' | 'handoff';
}

export interface HandoffTarget {
  thread: Thread;
  mode: 'fork' | 'handoff';
  worktreeAvailable: boolean;
  worktreeBranch: string | null;
  worktreeChanges: number;
}

interface Props {
  api: Api;
  agents: AgentInfo[];
  target: HandoffTarget;
  /** Draft key isolated from the source thread's own draft so cancelling restores it untouched. */
  draftKey?: string;
  /** Cached model catalogs by agent id (avoids flicker for the current thread's agent). */
  modelsByAgent?: Record<string, ModelOption[]>;
  /** Saved per-agent model defaults used when switching to a different agent. */
  modelPreferences?: Record<string, { model: string | null; effort: string | null; speed?: string | null }>;
  accounts?: DiscoveredAccount[];
  onAddAccount?: (account: DiscoveredAccount) => Promise<void>;
  onDiagnose?: (agent: string) => void;
  referenceSource?: ReferenceSource;
  reference?: ReferenceAction | null;
  onReferenceConsumed?: (id?: string) => void;
  note?: (DraftNote & { nonce: number }) | null;
  onNoteConsumed?: (id: string) => void;
  onNotesChange?: (notes: DraftNote[]) => void;
  quoteSource?: (threadId: string, turnId: string) => NoteSource | undefined;
  onError: (message: string) => void;
  onConfirm: (opts: HandoffChoice) => Promise<void> | void;
  onCancel: () => void;
}

/**
 * Inline handoff/fork composer: reuses the New Thread `<Composer>` geometry and
 * native `<AgentPicker>`, `<WorkspacePicker>`, and `<ModelPicker>` controls while omitting the
 * project, machine, and permission pickers that inherit from the source thread.
 */
export function HandoffComposer({
  api,
  agents,
  target,
  draftKey,
  modelsByAgent,
  modelPreferences,
  accounts,
  onAddAccount,
  onDiagnose,
  referenceSource,
  reference,
  onReferenceConsumed,
  note,
  onNoteConsumed,
  onNotesChange,
  quoteSource,
  onError,
  onConfirm,
  onCancel,
}: Props) {
  const { thread, mode, worktreeAvailable, worktreeBranch, worktreeChanges } = target;
  const isHandoff = mode === 'handoff';

  const selectableAgents = useMemo(() => {
    const visible = agents.filter((a) => a.available && !a.hidden);
    if (visible.some((a) => a.id === thread.agent)) return visible;
    const current = agents.find((a) => a.id === thread.agent);
    return current ? [current, ...visible] : visible;
  }, [agents, thread.agent]);

  const [agent, setAgent] = useState(thread.agent);
  const [models, setModels] = useState<ModelOption[]>(() => modelsByAgent?.[thread.agent] ?? []);
  const [model, setModel] = useState<string | null>(thread.model ?? null);
  const [effort, setEffort] = useState<string | null>(thread.effort ?? null);
  const [speed, setSpeed] = useState<string | null>(thread.speed ?? null);
  const [worktree, setWorktree] = useState(false);
  const [background, setBackground] = useState(false);

  const apiRef = useRef(api);
  apiRef.current = api;

  const loaderRef = useRef<ModelCatalogLoader | null>(null);
  if (!loaderRef.current) {
    loaderRef.current = createModelCatalogLoader({
      initialAgent: thread.agent,
      fetchModels: (targetAgent, refresh) => apiRef.current.models(targetAgent, refresh),
      onCommit: (_targetAgent, list) => {
        setModels(list);
        setModel((cur) => (cur && list.some((m) => m.id === cur || m.efforts?.some((e) => `${m.id}-${e}` === cur)) ? cur : null));
      },
    });
  }

  useEffect(() => {
    const loader = loaderRef.current!;
    loader.mount();
    return () => loader.dispose();
  }, []);

  // Sync if target changes while mounted (e.g. re-opening on another thread).
  useEffect(() => {
    loaderRef.current?.setActiveAgent(thread.agent);
    setAgent(thread.agent);
    setModels(modelsByAgent?.[thread.agent] ?? []);
    setModel(thread.model ?? null);
    setEffort(thread.effort ?? null);
    setSpeed(thread.speed ?? null);
    setWorktree(false);
    setBackground(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [thread.id, mode]);

  const activeAgent = selectableAgents.find((a) => a.id === agent);
  const activeCaps = activeAgent?.capabilities;
  const hasModelCatalog = activeCaps?.modelCatalog !== false;

  const fetchModels = (targetAgent: string, refresh = false) => {
    if (!targetAgent || !hasModelCatalog) return;
    void loaderRef.current?.load(targetAgent, refresh);
  };

  useEffect(() => {
    const loader = loaderRef.current!;
    loader.setActiveAgent(agent);
    const cached = modelsByAgent?.[agent];
    setModels(cached ?? []);
    if (!agent || !hasModelCatalog) return;
    void loader.load(agent, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, agent, hasModelCatalog, thread.id, mode]);

  // Allow Escape anywhere (when no popover/menu/dialog/lightbox is open) to leave handoff mode cleanly.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || e.isComposing) return;
      if (document.querySelector('.pop-panel, .menu-float, .dialog-backdrop, .lightbox')) return;
      e.preventDefault();
      onCancel();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onCancel]);

  const pickAgent = (next: string) => {
    loaderRef.current?.setActiveAgent(next);
    setAgent(next);
    if (next === thread.agent) {
      setModel(thread.model ?? null);
      setEffort(thread.effort ?? null);
      setSpeed(thread.speed ?? null);
    } else {
      const pref = modelPreferences?.[next];
      setModel(pref?.model ?? null);
      setEffort(pref?.effort ?? null);
      setSpeed(pref?.speed ?? null);
    }
  };

  const agentEfforts = activeCaps?.effortLevels ?? [];
  const effortLevels = effortsForModel(models, model, agentEfforts);
  const attachBlocked = activeAgent && !activeAgent.capabilities.images
    ? t('app.noImages', activeAgent.label)
    : imagesBlocked(models, model);
  const attachNote = imagesNote(models, model);

  const header = (
    <>
      {isHandoff ? (
        <AgentPicker
          api={api}
          agents={selectableAgents}
          value={agent}
          onChange={pickAgent}
          accounts={accounts}
          onAddAccount={onAddAccount}
        />
      ) : (
        <span className="handoff-agent-fixed">
          {activeAgent?.icon ? <AgentMark path={activeAgent.icon} size={14} /> : null}
          <span>{activeAgent?.label ?? thread.agent}</span>
        </span>
      )}
      {worktreeAvailable && (
        <WorkspacePicker
          branch={worktreeBranch}
          changes={worktreeChanges}
          worktree={worktree}
          onChange={setWorktree}
        />
      )}
      <button
        type="button"
        className={`tool-btn handoff-bg-toggle${background ? ' active' : ''}`}
        aria-pressed={background}
        title={t('actions.forkInBackgroundHint')}
        onClick={() => setBackground((v) => !v)}
      >
        <span>{t('actions.forkInBackground')}</span>
      </button>
      <span className="handoff-context-label">
        {isHandoff ? <IconHandover size={13} /> : <IconFork size={13} />}
        <span>{isHandoff ? t('actions.handoffContinue') : t('sidebar.fork')}</span>
      </span>
      <button
        type="button"
        className="handoff-exit-btn"
        aria-label={t('common.cancel')}
        title={`${t('common.cancel')} (Esc)`}
        onClick={onCancel}
      >
        <IconClose size={14} />
      </button>
    </>
  );

  const right = (
    <ModelPicker
      catalog={activeCaps?.modelCatalog}
      models={models}
      model={model}
      efforts={agentEfforts}
      effort={effort}
      speed={speed}
      onSpeed={activeCaps?.speed ? (v) => setSpeed(v) : undefined}
      onDiagnose={onDiagnose ? () => onDiagnose(agent) : undefined}
      onOpen={() => fetchModels(agent, true)}
      onModel={(v) => {
        setModel(v);
        const nextEfforts = effortsForModel(models, v, agentEfforts);
        if (effort && !nextEfforts.includes(effort)) setEffort(null);
        const nextSpeeds = speedsForModel(models, v);
        if (speed && !nextSpeeds.some((s) => s.id === speed)) setSpeed(null);
      }}
      onEffort={(v) => setEffort(v)}
    />
  );

  return (
    <Composer
      className="handoff-composer"
      draftKey={draftKey}
      running={false}
      allowEmptySend
      directAttach
      autoFocus
      onEscape={onCancel}
      sendLabel={(hasContent) =>
        hasContent
          ? background
            ? (isHandoff ? t('actions.handoffInBackground') : t('actions.forkAndSendBackground'))
            : (isHandoff ? t('actions.handoffAndSend') : t('actions.forkAndSend'))
          : (isHandoff ? t('actions.handoffContinue') : t('actions.forkConfirm'))
      }
      placeholder={isHandoff ? t('actions.forkPlaceholder') : t('actions.forkFullPlaceholder')}
      header={header}
      left={null}
      right={right}
      referenceSource={referenceSource}
      reference={reference}
      onReferenceConsumed={onReferenceConsumed}
      note={note ?? null}
      onNoteConsumed={onNoteConsumed}
      onNotesChange={onNotesChange}
      quoteSource={quoteSource}
      commands={[]}
      actions={[]}
      hiddenCommands={[]}
      onAction={() => undefined}
      uploadsBlocked={t('actions.forkImagesOnly')}
      attachBlocked={attachBlocked}
      attachNote={attachNote}
      onError={onError}
      queued={[]}
      onRemoveQueued={() => undefined}
      onEditQueued={async () => ({ text: '', images: [] })}
      onSendQueuedNow={() => undefined}
      restore={null}
      onStop={() => undefined}
      onSend={async (text, images, _mentions, _videos, _onCreated, references = []) => {
        const trimmed = text.trim();
        const hasContent = trimmed.length > 0 || images.length > 0 || references.length > 0;
        await onConfirm({
          agent: isHandoff ? agent : thread.agent,
          model: hasModelCatalog ? model : null,
          effort: effortLevels.length ? effort : null,
          speed: activeCaps?.speed ? speed : null,
          firstMessage: trimmed,
          images: images.map(({ data, mimeType }) => ({ data, mimeType })),
          references,
          worktree: worktreeAvailable && worktree,
          background: background && hasContent,
          lightweight: isHandoff,
          continueFromSource: isHandoff && !hasContent,
          forkKind: isHandoff ? 'handoff' : 'fork',
        });
      }}
    />
  );
}
