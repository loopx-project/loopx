/**
 * The inspector: the surface as JSON, the data it binds to, and the catalog to insert from.
 *
 * It edits a draft scoped strictly by `(hostKey, goalId, stage)`, and nothing reaches the hub until
 * Save. Switching stage preview loads that stage's own buffer/document while preserving unsaved
 * drafts on other stages, so an edit authored for one stage can never overwrite another. In-flight
 * saves bind their request payload and completion effects to their originating scope tuple.
 *
 * Save is refused while the draft fails the same validation the renderer applies, so a layout that
 * would be refused on screen is never stored. When this page refused the saved layout, the draft
 * starts from it: the issues are listed here as they are on the surface, and fixing them is a
 * matter of editing and saving. When the daemon refused it, only its reason is left; saving the
 * layout on screen replaces the refused one.
 */
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactElement } from 'react';
import type { Api } from '../api';
import {
  CATALOG_SPEC, GOAL_SURFACE_STAGES, asA2UISurface, catalogDescription, catalogRoleLabel, describeSurfaceIssue, validateA2UISurface,
  type A2UICatalogEntry, type A2UIComponent, type A2UIValidationIssue, type GoalSurfaceDocument, type GoalSurfaceStage,
} from '../a2ui/goal-surface';
import { t, type MessageKey } from '../i18n';
import { IconCheck, IconDatabase, IconList, IconSurface, IconXCircle } from './icons';

export interface GoalSurfaceInspectorScope {
  hostKey: string;
  goalId: string;
  stage: GoalSurfaceStage;
}

type Tab = 'surface' | 'data' | 'catalog';
type InspectorNote = { kind: 'idle' | 'saving' | 'saved' | 'failed' | 'inserted'; message?: string };
type DraftRecord = GoalSurfaceInspectorScope & { text: string };
type CommittedSnapshot = { previousBase: string; surfaceText: string };

const STAGE_KEYS: Record<GoalSurfaceStage, MessageKey> = {
  explore: 'a2ui.stage.explore',
  decide: 'a2ui.stage.decide',
  review: 'a2ui.stage.review',
  watch: 'a2ui.stage.watch',
};
const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const hasOwn = <T extends object>(record: T, key: string): boolean => Object.prototype.hasOwnProperty.call(record, key);
const pretty = (value: unknown): string => JSON.stringify(value, null, 2);
const scopeKey = (hostKey: string, goalId: string, stage: GoalSurfaceStage): string => JSON.stringify([hostKey, goalId, stage]);
/** How many issues are listed before the rest are only counted. */
const LISTED_ISSUES = 6;

export function GoalSurfaceInspector({ api, hostId = null, goalId, stage, shown, refused, writable, busy = false, onSaved }: {
  api: Api;
  /** Host identity scoping drafts and in-flight saves; null/empty for the local hub. */
  hostId?: string | null;
  goalId: string;
  /** The stage a saved layout belongs to: the one on screen. */
  stage: GoalSurfaceStage;
  /** No document is shown while a Goal refresh is pending or failed. */
  shown: GoalSurfaceDocument | null;
  /** The refused saved layout, when this page still has it and another one is on screen. */
  refused: { surface: unknown | null } | null;
  /** False when the hub stores no layouts: the JSON is then there to read. */
  writable: boolean;
  /** True while the parent is fetching a newly selected stage. */
  busy?: boolean;
  /** Called with the persisted stage and its owning scope once a save completes. */
  onSaved: (stage: GoalSurfaceStage, scope: GoalSurfaceInspectorScope) => void;
}) {
  const hostKey = hostId ?? '';
  const activeKey = scopeKey(hostKey, goalId, stage);
  const base = shown ? pretty(refused?.surface ?? shown.surface) : null;

  const [tab, setTab] = useState<Tab>('surface');
  const [drafts, setDrafts] = useState<Record<string, DraftRecord>>({});
  const [notes, setNotes] = useState<Record<string, InspectorNote>>({});
  const [committed, setCommitted] = useState<Record<string, CommittedSnapshot>>({});
  const inFlightRef = useRef<Map<string, number>>(new Map());
  const saveSeqRef = useRef(0);
  const mountedRef = useRef(true);
  const id = useId();

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  // Once the parent's live document catches up past the pre-save base, drop the optimistic committed snapshot.
  useEffect(() => {
    if (base === null) return;
    setCommitted(prev => {
      const entry = hasOwn(prev, activeKey) ? prev[activeKey] : undefined;
      if (!entry || entry.previousBase === base) return prev;
      const next = { ...prev };
      delete next[activeKey];
      return next;
    });
  }, [activeKey, base]);

  // Preserve per-stage edits without exposing stale data or save controls.
  if (!shown || base === null) return null;

  const committedEntry = hasOwn(committed, activeKey) ? committed[activeKey] : undefined;
  const effectiveBase = committedEntry && committedEntry.previousBase === base ? committedEntry.surfaceText : base;
  const activeDraft = hasOwn(drafts, activeKey) ? drafts[activeKey] : undefined;
  const text = activeDraft ? activeDraft.text : effectiveBase;
  const dirty = text !== effectiveBase;
  const note: InspectorNote = hasOwn(notes, activeKey) ? notes[activeKey] : { kind: 'idle' };
  const saving = note.kind === 'saving';

  const otherDraftStages = GOAL_SURFACE_STAGES.filter(
    candidate => candidate !== stage && hasOwn(drafts, scopeKey(hostKey, goalId, candidate)),
  );
  const stageLabel = t(STAGE_KEYS[stage]);

  let parsed: unknown = null;
  let broken = false;
  try { parsed = JSON.parse(text); } catch { broken = true; }
  const issues: A2UIValidationIssue[] | null = broken ? null : validateA2UISurface(parsed);
  const valid = issues !== null && issues.length === 0;
  const canInsert = isRecord(parsed) && Array.isArray(parsed.components);
  const data = shown.dataModel;

  const updateDraft = (nextText: string, nextNote: InspectorNote = { kind: 'idle' }) => {
    const targetKey = activeKey;
    const targetScope: GoalSurfaceInspectorScope = { hostKey, goalId, stage };
    setDrafts(prev => {
      if (nextText === effectiveBase) {
        if (!hasOwn(prev, targetKey)) return prev;
        const next = { ...prev };
        delete next[targetKey];
        return next;
      }
      return { ...prev, [targetKey]: { ...targetScope, text: nextText } };
    });
    setNotes(prev => {
      if (inFlightRef.current.has(targetKey)) return prev;
      return { ...prev, [targetKey]: nextNote };
    });
  };

  const resetDraft = () => {
    if (!dirty || busy || saving) return;
    const targetKey = activeKey;
    setDrafts(prev => {
      if (!hasOwn(prev, targetKey)) return prev;
      const next = { ...prev };
      delete next[targetKey];
      return next;
    });
    setNotes(prev => ({ ...prev, [targetKey]: { kind: 'idle' } }));
  };

  const save = async () => {
    if (!valid || !dirty || !writable || busy || saving) return;
    const targetScope: GoalSurfaceInspectorScope = { hostKey, goalId, stage };
    const targetKey = activeKey;
    if (activeDraft && (
      activeDraft.hostKey !== targetScope.hostKey
      || activeDraft.goalId !== targetScope.goalId
      || activeDraft.stage !== targetScope.stage
    )) {
      return;
    }
    const targetSurface = asA2UISurface(parsed);
    const savedText = text;
    const serverBaseAtStart = base;
    const seq = ++saveSeqRef.current;
    inFlightRef.current.set(targetKey, seq);
    setNotes(prev => ({ ...prev, [targetKey]: { kind: 'saving' } }));
    try {
      const saved = await api.putGoalSurface(targetScope.goalId, targetSurface, targetScope.stage);
      if (inFlightRef.current.get(targetKey) !== seq) return;
      inFlightRef.current.delete(targetKey);
      const savedStage: GoalSurfaceStage = saved?.stage ?? targetScope.stage;
      const committedText = pretty(saved?.surface ?? targetSurface);
      if (mountedRef.current) {
        setCommitted(prev => ({
          ...prev,
          [targetKey]: { previousBase: serverBaseAtStart, surfaceText: committedText },
        }));
        setDrafts(prev => {
          const existing = hasOwn(prev, targetKey) ? prev[targetKey] : undefined;
          if (!existing || existing.text !== savedText) return prev;
          const next = { ...prev };
          delete next[targetKey];
          return next;
        });
        setNotes(prev => ({ ...prev, [targetKey]: { kind: 'saved' } }));
      }
      onSaved(savedStage, targetScope);
    } catch (cause) {
      if (inFlightRef.current.get(targetKey) !== seq) return;
      inFlightRef.current.delete(targetKey);
      if (mountedRef.current) {
        setNotes(prev => ({
          ...prev,
          [targetKey]: { kind: 'failed', message: cause instanceof Error ? cause.message : String(cause) },
        }));
      }
    }
  };

  const insert = (entry: A2UICatalogEntry) => {
    if (!canInsert || !isRecord(parsed)) return;
    const components = (parsed.components as unknown[]).filter(isRecord).map(component => ({ ...component }));
    const taken = new Set(components.map(component => component.id));
    const stem = `custom-${entry.type.toLowerCase()}`;
    let next = stem;
    for (let count = 2; taken.has(next); count++) next = `${stem}-${count}`;
    // The sample is shared by every insert: the draft gets its own copy.
    components.push({ ...(JSON.parse(pretty(entry.sample)) as A2UIComponent), id: next });
    // A new component goes where it can be seen: at the end of the root, when the root holds children.
    const holds = (component: Record<string, unknown>) => component.type === 'Stack' || component.type === 'Grid' || component.type === 'Section';
    const root = components.find(component => component.id === parsed.rootId);
    const host = root && holds(root) ? root : components.find(holds);
    if (host) host.children = [...(Array.isArray(host.children) ? host.children : []), next];
    updateDraft(pretty({ ...parsed, components }), { kind: 'inserted', message: t('a2ui.inspector.inserted', entry.type) });
    setTab('surface');
  };

  const tabs: Array<{ id: Tab; label: string; icon: (props: { size?: number }) => ReactElement }> = [
    { id: 'surface', label: t('a2ui.inspector.tab.surface'), icon: IconSurface },
    { id: 'data', label: t('a2ui.inspector.tab.data'), icon: IconDatabase },
    { id: 'catalog', label: t('a2ui.inspector.tab.catalog', CATALOG_SPEC.length), icon: IconList },
  ];
  const onTabKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const index = tabs.findIndex(item => item.id === tab);
    const target = tabs[(index + (event.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
    setTab(target.id);
    document.getElementById(`${id}-${target.id}`)?.focus();
  };
  const footer = saving ? t('a2ui.inspector.saving')
    : note.kind === 'saved' ? t('a2ui.inspector.saved')
    : note.kind === 'failed' ? t('a2ui.inspector.saveFailed', note.message ?? '')
    : note.kind === 'inserted' ? note.message ?? ''
    : dirty ? t('a2ui.inspector.unsaved')
    : otherDraftStages.length ? t('a2ui.inspector.otherDrafts', otherDraftStages.map(item => t(STAGE_KEYS[item])).join(', '))
    : '';

  return <aside className="gs-inspector" aria-label={t('a2ui.inspector.title')} data-stage={stage}>
    <div className="gs-tabs" role="tablist" onKeyDown={onTabKey}>
      {tabs.map(item => <button key={item.id} type="button" role="tab" id={`${id}-${item.id}`} className="gs-tab"
        aria-selected={tab === item.id} aria-controls={`${id}-panel`} tabIndex={tab === item.id ? 0 : -1}
        onClick={() => setTab(item.id)}>
        <item.icon size={14} /><span>{item.label}</span>
      </button>)}
      <span className="gs-inspector-stage" data-testid="gs-inspector-stage" data-stage={stage} data-dirty={dirty || undefined}>
        {stageLabel}
      </span>
    </div>
    <div className="gs-inspector-body" role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-${tab}`}>
      {tab === 'surface' && <div className="gs-editor">
        <textarea className="gs-json" aria-label={t('a2ui.inspector.editor')} spellCheck={false} value={text} readOnly={!writable}
          onChange={event => updateDraft(event.target.value)} />
        <div className="gs-editor-status" role="status">
          {broken ? <span className="gs-verdict" data-tone="danger"><IconXCircle size={13} />{t('a2ui.inspector.notJson')}</span>
            : issues?.length ? <span className="gs-verdict" data-tone="danger"><IconXCircle size={13} />{t('a2ui.inspector.invalid', issues.length)}</span>
            : <span className="gs-verdict" data-tone="positive"><IconCheck size={13} />{t('a2ui.inspector.valid')}</span>}
        </div>
        {(issues?.length ?? 0) > 0 && <ul className="gs-issues">
          {(issues ?? []).slice(0, LISTED_ISSUES).map((issue, index) => <li key={index}>
            <code>{issue.path || '/'}</code><span>{describeSurfaceIssue(issue)}</span>
          </li>)}
        </ul>}
      </div>}
      {tab === 'data' && <div className="gs-tree">
        {Object.entries(data).map(([key, value]) => <details key={key} className="gs-tree-key" open={key === 'goal'}>
          <summary>
            <code>{`/${key}`}</code>
            <span className="gs-tree-hint">{Array.isArray(value) ? `array · ${value.length}` : value === null ? 'null' : typeof value}</span>
          </summary>
          <pre className="gs-json gs-json-read">{pretty(value)}</pre>
        </details>)}
      </div>}
      {tab === 'catalog' && <ul className="gs-catalog">
        {CATALOG_SPEC.map(entry => <li key={entry.type} className="gs-catalog-item">
          <div className="gs-catalog-text">
            <p className="gs-row-title"><code>{entry.type}</code><span className="gs-meta">{catalogRoleLabel(entry.role)}</span></p>
            <p className="gs-row-detail">{catalogDescription(entry.type)}</p>
          </div>
          <button type="button" className="ghost" disabled={!writable || !canInsert} onClick={() => insert(entry)}>{t('a2ui.inspector.insert')}</button>
        </li>)}
      </ul>}
    </div>
    <div className="gs-inspector-foot">
      <span className="gs-meta" role="status">{footer}</span>
      <button type="button" className="ghost" data-testid="gs-inspector-reset" disabled={!dirty || busy || saving} onClick={resetDraft}>
        {t('a2ui.inspector.reset')}
      </button>
      {writable && <button type="button" className="primary" data-testid="gs-inspector-save" data-stage={stage}
        title={t('a2ui.inspector.saveStage', stageLabel)} disabled={!valid || !dirty || busy || saving} onClick={() => void save()}>
        {t('a2ui.inspector.save')}
      </button>}
    </div>
  </aside>;
}
