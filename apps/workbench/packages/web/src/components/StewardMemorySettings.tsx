import { useCallback, useEffect, useState } from 'react';
import type {
  Api,
  StewardMemoryHealthStatus,
  StewardMemoryPreference,
  StewardMemorySearchOutcome,
  StewardMemorySettings as StewardMemorySettingsValue,
  StewardMemoryView,
} from '../api';
import { t } from '../i18n';
import { SettingsSection, usePageDraft } from './PageNavigation';

const TIMEOUT_OPTIONS = [1, 2, 3, 5, 8, 10, 15] as const;

function healthLabel(status: StewardMemoryHealthStatus): string {
  switch (status) {
    case 'healthy': return t('stewardMemory.health.healthy');
    case 'disabled': return t('stewardMemory.health.disabled');
    case 'not_configured': return t('stewardMemory.health.notConfigured');
    case 'timeout': return t('stewardMemory.health.timeout');
    default: return t('stewardMemory.health.unreachable');
  }
}

function searchLabel(status: StewardMemorySearchOutcome): string {
  switch (status) {
    case 'hits': return t('stewardMemory.search.hits');
    case 'none': return t('stewardMemory.search.none');
    case 'timeout': return t('stewardMemory.search.timeout');
    case 'failed': return t('stewardMemory.search.failed');
    default: return t('stewardMemory.search.off');
  }
}

export function StewardMemorySettings({ api }: { api: Api }) {
  const [view, setView] = useState<StewardMemoryView | null>(null);
  const [draft, setDraft] = useState<StewardMemorySettingsValue | null>(null);
  const [savedJson, setSavedJson] = useState('null');
  const [error, setError] = useState('');
  const [prefError, setPrefError] = useState('');
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [retry, setRetry] = useState(0);

  const [editingTopic, setEditingTopic] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [topicInput, setTopicInput] = useState('');
  const [contentInput, setContentInput] = useState('');
  const [prefBusy, setPrefBusy] = useState(false);

  const applyView = useCallback((next: StewardMemoryView) => {
    setView(next);
    setDraft(next.settings);
    setSavedJson(JSON.stringify(next.settings));
  }, []);

  useEffect(() => {
    let live = true;
    setError('');
    void api.stewardMemory()
      .then(next => { if (live) applyView(next); })
      .catch(e => { if (live) setError(e instanceof Error ? e.message : String(e)); });
    return () => { live = false; };
  }, [api, retry, applyView]);

  const dirty = draft !== null && JSON.stringify(draft) !== savedJson;
  usePageDraft(dirty || creating || editingTopic !== null, saving || prefBusy);

  const saveSettings = async (override?: StewardMemorySettingsValue) => {
    const target = override ?? draft;
    if (!target) return;
    setSaving(true);
    setError('');
    setSavedNotice(false);
    try {
      const next = await api.saveStewardMemorySettings(target);
      applyView(next);
      setSavedNotice(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const startCreate = () => {
    setCreating(true);
    setEditingTopic(null);
    setTopicInput('');
    setContentInput('');
    setPrefError('');
  };

  const startEdit = (pref: StewardMemoryPreference) => {
    setCreating(false);
    setEditingTopic(pref.topic);
    setTopicInput(pref.topic);
    setContentInput(pref.content);
    setPrefError('');
  };

  const cancelEditor = () => {
    setCreating(false);
    setEditingTopic(null);
    setTopicInput('');
    setContentInput('');
    setPrefError('');
  };

  const savePreference = async () => {
    const topic = topicInput.trim();
    const content = contentInput.trim();
    if (!topic) { setPrefError(t('stewardMemory.topicRequired')); return; }
    if (!content) { setPrefError(t('stewardMemory.contentRequired')); return; }
    setPrefBusy(true);
    setPrefError('');
    try {
      const next = await api.saveStewardMemoryPreference(topic, content);
      applyView(next);
      cancelEditor();
    } catch (e) {
      setPrefError(e instanceof Error ? e.message : String(e));
    } finally {
      setPrefBusy(false);
    }
  };

  const deletePreference = async (topic: string) => {
    setPrefBusy(true);
    setPrefError('');
    try {
      const next = await api.deleteStewardMemoryPreference(topic);
      applyView(next);
      if (editingTopic === topic) cancelEditor();
    } catch (e) {
      setPrefError(e instanceof Error ? e.message : String(e));
    } finally {
      setPrefBusy(false);
    }
  };

  if (!view || !draft) {
    return (
      <SettingsSection title={t('stewardMemory.name')} className="personal-settings">
        {error ? (
          <p role="alert" className="panel-error">
            {error} <button className="ghost" onClick={() => setRetry(n => n + 1)}>{t('common.retry')}</button>
          </p>
        ) : (
          <p role="status">{t('common.loading')}</p>
        )}
      </SettingsSection>
    );
  }

  const healthTone = view.health.status === 'healthy' ? 'ok' : view.health.status === 'disabled' ? 'muted' : 'warn';
  const lastRecall = view.lastRecall;
  const searchTone = lastRecall?.search === 'hits' ? 'ok' : lastRecall?.search === 'timeout' || lastRecall?.search === 'failed' ? 'warn' : 'muted';

  return (
    <SettingsSection
      busy={saving || prefBusy}
      title={t('stewardMemory.name')}
      className="personal-settings steward-memory-page"
      actions={
        <>
          <span role="status">{savedNotice && !dirty ? t('settings.saved') : ''}</span>
          <button className="primary" disabled={!dirty || saving} onClick={() => void saveSettings()}>
            {t(saving ? 'general.saving' : 'personal.save')}
          </button>
        </>
      }
    >
      <div className="personal-setting-line steward-memory-status-row">
        <span>
          {t('stewardMemory.connection')}
          <small>{view.actorPeerId}{view.health.version ? ` · v${view.health.version}` : ''}</small>
        </span>
        <div className="steward-memory-status-actions">
          <span className={`steward-memory-badge tone-${healthTone}`} role="status">
            {healthLabel(view.health.status)}
          </span>
          <button type="button" className="ghost" disabled={saving || prefBusy} onClick={() => setRetry(n => n + 1)}>
            {t('common.retry')}
          </button>
        </div>
      </div>

      <div className="personal-setting-line">
        <span>
          {t('stewardMemory.enabled')}
          <small>{t('stewardMemory.enabledHint')}</small>
        </span>
        <button
          type="button"
          className="personal-switch"
          role="switch"
          aria-label={t('stewardMemory.enabled')}
          aria-checked={draft.enabled}
          disabled={saving}
          onClick={() => setDraft({ ...draft, enabled: !draft.enabled })}
        >
          <span />
        </button>
      </div>

      {draft.enabled && (
        <>
          <div className="personal-setting-line">
            <span>
              {t('stewardMemory.autoRecall')}
              <small>{t('stewardMemory.autoRecallHint')}</small>
            </span>
            <button
              type="button"
              className="personal-switch"
              role="switch"
              aria-label={t('stewardMemory.autoRecall')}
              aria-checked={draft.auto_recall}
              disabled={saving}
              onClick={() => setDraft({ ...draft, auto_recall: !draft.auto_recall })}
            >
              <span />
            </button>
          </div>

          <div className="personal-setting-line">
            <label htmlFor="steward-memory-user-space">{t('stewardMemory.userSpace')}</label>
            <input
              id="steward-memory-user-space"
              className="steward-memory-input"
              value={draft.user_space}
              disabled={saving}
              onChange={e => setDraft({ ...draft, user_space: e.target.value })}
            />
          </div>

          <div className="personal-setting-line">
            <label htmlFor="steward-memory-timeout">{t('stewardMemory.timeout')}</label>
            <select
              id="steward-memory-timeout"
              className="steward-memory-select"
              value={draft.recall_timeout_seconds}
              disabled={saving}
              onChange={e => setDraft({ ...draft, recall_timeout_seconds: Number(e.target.value) })}
            >
              {TIMEOUT_OPTIONS.map(sec => (
                <option key={sec} value={sec}>{sec}s</option>
              ))}
            </select>
          </div>
        </>
      )}

      {view.health.error && view.settings.enabled && (
        <p className="panel-error" role="alert">{view.health.error}</p>
      )}
      {error && <p className="panel-error" role="alert">{error}</p>}

      {view.settings.enabled && (
        <section className="steward-memory-telemetry" aria-label={t('stewardMemory.telemetryTitle')}>
          <div className="steward-memory-prefs-head">
            <div>
              <h3>{t('stewardMemory.telemetryTitle')}</h3>
              <small>
                {t('stewardMemory.telemetrySessionSync')}: {view.sessionSync.memoryTypes.join(' · ')}
              </small>
            </div>
            {lastRecall && (
              <span className={`steward-memory-badge tone-${searchTone}`}>
                {searchLabel(lastRecall.search)} · {lastRecall.latencyMs}ms
              </span>
            )}
          </div>
          {!lastRecall ? (
            <p className="steward-memory-empty">{t('stewardMemory.telemetryEmpty')}</p>
          ) : (
            <div className="steward-memory-telemetry-card">
              <div className="steward-memory-telemetry-metrics">
                <span>{t('stewardMemory.telemetryOwnerFiles')}: <strong>{lastRecall.ownerFiles}</strong></span>
                <span>{t('stewardMemory.telemetrySearch')}: <strong>{searchLabel(lastRecall.search)}</strong></span>
                <span>{lastRecall.hits.length} hit(s)</span>
              </div>
              {lastRecall.hits.length > 0 && (
                <ul className="steward-memory-hit-list">
                  {lastRecall.hits.map(hit => (
                    <li key={hit.uri} className="steward-memory-hit-row">
                      <span className="steward-memory-hit-uri">{hit.uri}</span>
                      <span className="steward-memory-hit-score">{Math.round(hit.score * 100)}%</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </section>
      )}

      {view.settings.enabled && (
        <section className="steward-memory-prefs" aria-label={t('stewardMemory.preferencesTitle')}>
          <div className="steward-memory-prefs-head">
            <div>
              <h3>{t('stewardMemory.preferencesTitle')}</h3>
              <small>{t('stewardMemory.preferencesHint')}</small>
            </div>
            {view.health.status === 'healthy' && !creating && (
              <button type="button" className="ghost" disabled={prefBusy} onClick={startCreate}>
                {t('stewardMemory.addPreference')}
              </button>
            )}
          </div>

          {(creating || editingTopic !== null) && (
            <div className="steward-memory-editor">
              <label className="steward-memory-field">
                <span>{t('stewardMemory.topicLabel')}</span>
                <input
                  aria-label={t('stewardMemory.topicLabel')}
                  placeholder="pr-monitor-strategy-and-mergeability"
                  value={topicInput}
                  disabled={prefBusy || editingTopic !== null}
                  onChange={e => setTopicInput(e.target.value)}
                />
              </label>
              <label className="steward-memory-field">
                <span>{t('stewardMemory.contentLabel')}</span>
                <textarea
                  aria-label={t('stewardMemory.contentLabel')}
                  rows={4}
                  maxLength={1200}
                  placeholder={t('stewardMemory.contentPlaceholder')}
                  value={contentInput}
                  disabled={prefBusy}
                  onChange={e => setContentInput(e.target.value)}
                />
              </label>
              <div className="steward-memory-editor-actions">
                <button type="button" className="ghost" disabled={prefBusy} onClick={cancelEditor}>
                  {t('common.cancel')}
                </button>
                <button type="button" className="primary" disabled={prefBusy} onClick={() => void savePreference()}>
                  {t(prefBusy ? 'general.saving' : 'personal.save')}
                </button>
              </div>
            </div>
          )}

          {prefError && <p className="panel-error" role="alert">{prefError}</p>}

          {view.omittedTopics.length > 0 && (
            <p className="steward-memory-omitted">
              {t('stewardMemory.omittedHint')} {view.omittedTopics.join(', ')}
            </p>
          )}

          {view.preferences.length === 0 ? (
            <p className="steward-memory-empty">{t('stewardMemory.empty')}</p>
          ) : (
            <ul className="steward-memory-pref-list">
              {view.preferences.map(pref => (
                <li key={pref.topic} className="steward-memory-pref-card">
                  <div className="steward-memory-pref-top">
                    <div className="steward-memory-pref-title">
                      <strong>{pref.topic}</strong>
                    </div>
                    <div className="steward-memory-pref-actions">
                      <button type="button" className="ghost" disabled={prefBusy} onClick={() => startEdit(pref)}>
                        {t('stewardMemory.edit')}
                      </button>
                      <button type="button" className="ghost" disabled={prefBusy} onClick={() => void deletePreference(pref.topic)}>
                        {t('stewardMemory.delete')}
                      </button>
                    </div>
                  </div>
                  <p className="steward-memory-pref-body">{pref.content}</p>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </SettingsSection>
  );
}
