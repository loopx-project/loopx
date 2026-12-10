/**
 * The inspector: the surface as JSON, the data it binds to, and the catalog to insert from.
 *
 * It edits a draft, and nothing reaches the hub until Save. Save is refused while the draft fails
 * the same validation the renderer applies, so a layout that would be refused on screen is never
 * stored. When this page refused the saved layout, the draft starts from it: the issues are listed
 * here as they are on the surface, and fixing them is a matter of editing and saving. When the
 * daemon refused it, only its reason is left; saving the layout on screen replaces the refused one.
 */
import { useId, useState, type KeyboardEvent, type ReactElement } from 'react';
import type { Api } from '../api';
import {
  CATALOG_SPEC, asA2UISurface, catalogDescription, catalogRoleLabel, describeSurfaceIssue, validateA2UISurface,
  type A2UICatalogEntry, type A2UIComponent, type A2UIValidationIssue, type GoalSurfaceDocument, type GoalSurfaceStage,
} from '../a2ui/goal-surface';
import { t } from '../i18n';
import { IconCheck, IconDatabase, IconList, IconSurface, IconXCircle } from './icons';

type Tab = 'surface' | 'data' | 'catalog';
const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const pretty = (value: unknown): string => JSON.stringify(value, null, 2);
/** How many issues are listed before the rest are only counted. */
const LISTED_ISSUES = 6;

export function GoalSurfaceInspector({ api, goalId, stage, shown, refused, writable, onSaved }: {
  api: Api;
  goalId: string;
  /** The stage a saved layout belongs to: the one on screen. */
  stage: GoalSurfaceStage;
  /** The layout and data on screen. */
  shown: GoalSurfaceDocument;
  /** The refused saved layout, when this page still has it and another one is on screen. */
  refused: { surface: unknown | null } | null;
  /** False when the hub stores no layouts: the JSON is then there to read. */
  writable: boolean;
  /** The stage the saved layout belongs to: the daemon makes it the Goal's stage. */
  onSaved: (stage: GoalSurfaceStage) => void;
}) {
  const [tab, setTab] = useState<Tab>('surface');
  const base = pretty(refused?.surface ?? shown.surface);
  const [edit, setEdit] = useState(() => ({ base, text: base }));
  // With nothing typed, the draft follows the layout on screen; with edits pending it keeps them.
  if (edit.base !== base && edit.text === edit.base) setEdit({ base, text: base });
  const [note, setNote] = useState<{ kind: 'idle' | 'saving' | 'saved' | 'failed' | 'inserted'; message?: string }>({ kind: 'idle' });
  const id = useId();
  const dirty = edit.text !== edit.base;

  let parsed: unknown = null;
  let broken = false;
  try { parsed = JSON.parse(edit.text); } catch { broken = true; }
  const issues: A2UIValidationIssue[] | null = broken ? null : validateA2UISurface(parsed);
  const valid = issues !== null && issues.length === 0;
  const canInsert = isRecord(parsed) && Array.isArray(parsed.components);
  const data = shown.dataModel;

  const save = async () => {
    if (!valid || !dirty || !writable || note.kind === 'saving') return;
    setNote({ kind: 'saving' });
    try {
      const saved = await api.putGoalSurface(goalId, asA2UISurface(parsed), stage);
      setNote({ kind: 'saved' });
      onSaved(saved.stage);
    } catch (cause) {
      setNote({ kind: 'failed', message: cause instanceof Error ? cause.message : String(cause) });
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
    setEdit({ base, text: pretty({ ...parsed, components }) });
    setNote({ kind: 'inserted', message: t('a2ui.inspector.inserted', entry.type) });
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
  const footer = note.kind === 'saving' ? t('a2ui.inspector.saving')
    : note.kind === 'saved' ? t('a2ui.inspector.saved')
    : note.kind === 'failed' ? t('a2ui.inspector.saveFailed', note.message ?? '')
    : note.kind === 'inserted' ? note.message ?? ''
    : dirty ? t('a2ui.inspector.unsaved')
    : '';

  return <aside className="gs-inspector" aria-label={t('a2ui.inspector.title')}>
    <div className="gs-tabs" role="tablist" onKeyDown={onTabKey}>
      {tabs.map(item => <button key={item.id} type="button" role="tab" id={`${id}-${item.id}`} className="gs-tab"
        aria-selected={tab === item.id} aria-controls={`${id}-panel`} tabIndex={tab === item.id ? 0 : -1}
        onClick={() => setTab(item.id)}>
        <item.icon size={14} /><span>{item.label}</span>
      </button>)}
    </div>
    <div className="gs-inspector-body" role="tabpanel" id={`${id}-panel`} aria-labelledby={`${id}-${tab}`}>
      {tab === 'surface' && <div className="gs-editor">
        <textarea className="gs-json" aria-label={t('a2ui.inspector.editor')} spellCheck={false} value={edit.text} readOnly={!writable}
          onChange={event => { setEdit({ base, text: event.target.value }); setNote({ kind: 'idle' }); }} />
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
      <button type="button" className="ghost" disabled={!dirty || note.kind === 'saving'} onClick={() => { setEdit({ base, text: base }); setNote({ kind: 'idle' }); }}>
        {t('a2ui.inspector.reset')}
      </button>
      {writable && <button type="button" className="primary" disabled={!valid || !dirty || note.kind === 'saving'} onClick={() => void save()}>
        {t('a2ui.inspector.save')}
      </button>}
    </div>
  </aside>;
}
