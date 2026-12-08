import { useEffect, useId, useState } from 'react';
import type { Api, PushSettings, PushStatus } from '../api';
import { t } from '../i18n';
import {
  applyNotificationPreset,
  buildPushSettingsSavePayload,
  detectNotificationPreset,
  extractHeldPushSummary,
  isValidClockTime,
  localTimeZone,
  normalizeQuietHours,
  NOTIFICATION_PRESET_IDS,
  type NotificationPresetId,
} from '../notifications-config';
import { SettingsSection, usePageDraft } from './PageNavigation';
import { IconChevron } from './icons';

function reason(value: string | null) {
  switch (value) {
    case 'cli_missing':
      return t('push.cliMissing');
    case 'bot_not_ready':
      return t('push.botMissing');
    case 'timeout':
      return t('push.timeout');
    case 'notice_rate_limit':
    case 'hourly_rate_limit':
      return t('push.dropped');
    case 'covered_by_feishu_chat':
      return t('push.reason.coveredByFeishuChat');
    case 'quiet_hours':
      return t('push.reason.quietHours');
    case 'recipient_missing':
      return t('push.recipientMissing');
    case 'invalid_status':
      return t('push.invalidStatus');
    default:
      return t('push.failed');
  }
}

function resultLabel(result: 'queued' | 'sent' | 'failed' | 'dropped' | 'held') {
  return result === 'held' ? t('push.held') : t(`push.${result}` as const);
}

/**
 * Local session push settings panel:
 * - Three one-click presets ("Quiet Steward", "All Realtime", "Web Only")
 * - Optional Quiet Hours (gracefully compatible with older Daemons without `quietHours`)
 * - Optional Held Pushes viewer (silently hidden when backend does not expose held items)
 * - Compact 1-line status when Feishu Chat is active (no duplicate push for Feishu-origin turns)
 */
export function PushSettingsPanel({
  api,
  embedded = false,
  feishuChatEnabled = false,
  onOpenFeishuBot,
}: {
  api: Api;
  embedded?: boolean;
  feishuChatEnabled?: boolean;
  onOpenFeishuBot?: () => void;
}) {
  const idPrefix = useId();
  const [value, setValue] = useState<PushSettings | null>(null);
  const [status, setStatus] = useState<PushStatus | null>(null);
  const [serverHadQuietHours, setServerHadQuietHours] = useState(false);
  const [quietHoursTouched, setQuietHoursTouched] = useState(false);
  const [quietHoursNotice, setQuietHoursNotice] = useState('');
  const [expanded, setExpanded] = useState(false);
  const [heldExpanded, setHeldExpanded] = useState(false);
  const [records, setRecords] = useState<PushStatus['records'] | null>(null);
  const [recordError, setRecordError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [tested, setTested] = useState(false);
  const [saved, setSaved] = useState('');
  const [savedNotice, setSavedNotice] = useState(false);

  const dirty = value !== null && JSON.stringify(value) !== saved;
  usePageDraft(dirty, busy);

  const load = () => {
    setError('');
    setQuietHoursNotice('');
    void Promise.all([api.pushSettings(), api.pushStatus()])
      .then(([v, s]) => {
        setValue(v);
        setSaved(JSON.stringify(v));
        setServerHadQuietHours(v.quietHours !== undefined);
        setQuietHoursTouched(false);
        setStatus(s);
      })
      .catch((e) => setError(String(e)));
  };
  useEffect(load, [api]);

  const loadRecords = () => {
    setRecords(null);
    setRecordError('');
    void api
      .pushStatus(true)
      .then((s) => {
        setStatus(s);
        setRecords(s.records);
      })
      .catch((e) => setRecordError(String(e)));
  };

  const quietHours = normalizeQuietHours(value?.quietHours, localTimeZone());
  const quietHoursValid = !quietHours.enabled || (isValidClockTime(quietHours.start) && isValidClockTime(quietHours.end));
  const activePreset = value ? detectNotificationPreset(value) : null;
  const heldSummary = extractHeldPushSummary(status, records);
  const last = status?.records[0];

  const applyPreset = (preset: NotificationPresetId) => {
    if (!value || busy) return;
    const next = applyNotificationPreset(value, preset, {
      timeZone: quietHours.timeZone ?? localTimeZone(),
      includeQuietHours: serverHadQuietHours || value.quietHours !== undefined || preset === 'quiet_steward',
    });
    if (next.quietHours !== undefined) setQuietHoursTouched(true);
    setQuietHoursNotice('');
    setValue(next);
  };

  const updateQuietHours = (patch: Partial<NonNullable<PushSettings['quietHours']>>) => {
    if (!value || busy) return;
    setQuietHoursTouched(true);
    setQuietHoursNotice('');
    setValue({
      ...value,
      quietHours: {
        ...normalizeQuietHours(value.quietHours, localTimeZone()),
        ...patch,
      },
    });
  };

  const save = async () => {
    if (!value || busy || !quietHoursValid) return;
    setBusy(true);
    setError('');
    setSavedNotice(false);
    setQuietHoursNotice('');
    try {
      const payload = buildPushSettingsSavePayload(value, serverHadQuietHours, quietHoursTouched);
      const sentQuietEnabled = payload.quietHours?.enabled === true;
      const next = await api.savePushSettings(payload);
      setValue(next);
      setSaved(JSON.stringify(next));
      setServerHadQuietHours(next.quietHours !== undefined);
      setQuietHoursTouched(false);
      setSavedNotice(true);
      if (sentQuietEnabled && next.quietHours === undefined) {
        setQuietHoursNotice(t('push.quietHoursUnsupported'));
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const sendTest = () => {
    if (!value || busy || !quietHoursValid) return;
    setBusy(true);
    setError('');
    setTested(false);
    const payload = buildPushSettingsSavePayload(value, serverHadQuietHours, quietHoursTouched);
    void api
      .savePushSettings(payload)
      .then((next) => {
        setValue(next);
        setSaved(JSON.stringify(next));
        setServerHadQuietHours(next.quietHours !== undefined);
        setQuietHoursTouched(false);
        return api.testPush();
      })
      .then(() => {
        setTested(true);
        return api.pushStatus();
      })
      .then((s) => {
        setStatus(s);
        if (expanded) loadRecords();
      })
      .catch((e) => setError(String(e)))
      .finally(() => setBusy(false));
  };

  const saveControls = (
    <div className="push-save-controls">
      <span role="status">{savedNotice && value && !dirty ? t('settings.saved') : ''}</span>
      <button
        type="button"
        className="primary"
        disabled={!value || busy || !quietHoursValid}
        onClick={() => void save()}
      >
        {t(busy ? 'general.saving' : 'personal.save')}
      </button>
    </div>
  );

  const body = (
    <>
      {!value && !error && <p role="status">{t('common.loading')}</p>}
      {value && (
        <>
          <div className="notify-presets" role="group" aria-label={t('push.presets.label')}>
            {NOTIFICATION_PRESET_IDS.map((preset) => (
              <button
                key={preset}
                type="button"
                className={`notify-preset-btn${activePreset === preset ? ' is-active' : ''}`}
                data-push-preset={preset}
                aria-pressed={activePreset === preset}
                disabled={busy}
                onClick={() => applyPreset(preset)}
              >
                {t(`push.preset.${preset}` as const)}
              </button>
            ))}
          </div>

          {feishuChatEnabled && (
            <p className="push-feishu-dedup-line" role="status" data-testid="push-feishu-dedup-note">
              <span>{t('push.feishuChatActiveNote')}</span>
              {onOpenFeishuBot && (
                <button type="button" className="text-btn" onClick={onOpenFeishuBot}>
                  {t('push.feishuChatManage')}
                </button>
              )}
            </p>
          )}

          {(['enabled', 'waiting', 'failure', 'notice', 'scheduled'] as const).map((key, i) => (
            <div key={key}>
              <div className="personal-setting-line">
                <span>
                  {t(`push.${key}`)}
                  {key === 'enabled' && (
                    <small className={status?.botReady ? '' : 'personal-warning'}>
                      {status?.botReady ? t('push.ready') : status ? reason(status.reason) : t('common.loading')}
                    </small>
                  )}
                </span>
                <button
                  type="button"
                  className="personal-switch"
                  role="switch"
                  aria-label={t(`push.${key}`)}
                  aria-checked={value[key]}
                  disabled={busy}
                  onClick={() => setValue({ ...value, [key]: !value[key] })}
                >
                  <span />
                </button>
              </div>
              {i === 0 && (
                <>
                  <label className="personal-setting-line">
                    <span>{t('push.recipient')}</span>
                    <input
                      value={value.recipient}
                      disabled={busy}
                      onChange={(e) => setValue({ ...value, recipient: e.target.value })}
                    />
                  </label>
                  <label className="personal-setting-line">
                    <span>
                      {t('push.address')}
                      <small>{t('push.addressHint')}</small>
                    </span>
                    <input
                      placeholder={t('push.optional')}
                      value={value.baseUrl}
                      disabled={busy}
                      onChange={(e) => setValue({ ...value, baseUrl: e.target.value })}
                    />
                  </label>
                </>
              )}
            </div>
          ))}

          <div className="push-quiet-hours" data-testid="push-quiet-hours">
            <div className="personal-setting-line">
              <span>
                {t('push.quietHours.title')}
                {quietHours.enabled && (
                  <small>
                    {quietHours.start} – {quietHours.end} · {quietHours.timeZone}
                  </small>
                )}
              </span>
              <button
                type="button"
                className="personal-switch"
                role="switch"
                aria-label={t('push.quietHours.title')}
                aria-checked={quietHours.enabled}
                disabled={busy}
                onClick={() => updateQuietHours({ enabled: !quietHours.enabled })}
              >
                <span />
              </button>
            </div>
            {quietHours.enabled && (
              <div className="push-quiet-hours-fields">
                <label className="goal-task-field" htmlFor={`${idPrefix}-qh-start`}>
                  <span>{t('push.quietHours.start')}</span>
                  <input
                    id={`${idPrefix}-qh-start`}
                    type="time"
                    value={quietHours.start}
                    aria-invalid={!isValidClockTime(quietHours.start)}
                    disabled={busy}
                    onChange={(e) => updateQuietHours({ start: e.target.value })}
                  />
                </label>
                <label className="goal-task-field" htmlFor={`${idPrefix}-qh-end`}>
                  <span>{t('push.quietHours.end')}</span>
                  <input
                    id={`${idPrefix}-qh-end`}
                    type="time"
                    value={quietHours.end}
                    aria-invalid={!isValidClockTime(quietHours.end)}
                    disabled={busy}
                    onChange={(e) => updateQuietHours({ end: e.target.value })}
                  />
                </label>
              </div>
            )}
            {quietHoursNotice && (
              <p className="loopx-notify-note" data-testid="push-quiet-hours-notice">
                {quietHoursNotice}
              </p>
            )}
          </div>

          {heldSummary.supported && (
            <div className="push-held-section" data-testid="push-held-section">
              <button
                type="button"
                className="text-btn"
                aria-expanded={heldExpanded}
                onClick={() => {
                  if (!heldExpanded && !records) loadRecords();
                  setHeldExpanded((open) => !open);
                }}
              >
                {t('push.heldTitle', heldSummary.count)}
                <IconChevron size={12} open={heldExpanded} />
              </button>
              {heldExpanded && (
                <div className="push-records push-held-records">
                  {heldSummary.items.length === 0 ? (
                    <p>{t('push.heldEmpty')}</p>
                  ) : (
                    heldSummary.items.map((item) => (
                      <div key={item.key}>
                        <time>{new Date(item.at).toLocaleString()}</time>
                        <span>{item.title || item.kind}</span>
                        <span>{item.reason ? reason(item.reason) : t('push.held')}</span>
                      </div>
                    ))
                  )}
                </div>
              )}
            </div>
          )}

          <div className="push-bottom">
            <button
              type="button"
              className="text-btn"
              aria-expanded={expanded}
              onClick={() => {
                if (!expanded) loadRecords();
                setExpanded(!expanded);
              }}
            >
              {t('push.recent')}{' '}
              {last
                ? `${new Date(last.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} ${resultLabel(last.result)}`
                : t('push.none')}
              <IconChevron size={12} open={expanded} />
            </button>
            <div className="settings-actions-inline">
              <button type="button" className="ghost" disabled={busy || !quietHoursValid} onClick={sendTest}>
                {t('push.test')}
              </button>
              {embedded && saveControls}
            </div>
          </div>

          {tested && (
            <p className="push-test-result" role="status">
              {t('push.testQueued')}
            </p>
          )}
          {expanded && (
            <div className="push-records">
              {!records && !recordError && <p>{t('common.loading')}</p>}
              {recordError && (
                <p role="alert">
                  {recordError}{' '}
                  <button type="button" className="ghost" onClick={loadRecords}>
                    {t('common.retry')}
                  </button>
                </p>
              )}
              {records?.length === 0 && <p>{t('push.none')}</p>}
              {records?.map((record) => (
                <div key={record.key}>
                  <time>{new Date(record.at).toLocaleString()}</time>
                  <span>{record.title || t('push.test')}</span>
                  <span className={record.result === 'failed' ? 'personal-warning' : ''}>
                    {resultLabel(record.result)}
                    {record.reason && ` · ${reason(record.reason)}`}
                  </span>
                </div>
              ))}
            </div>
          )}
        </>
      )}
      {error && (
        <p className="panel-error" role="alert">
          {error}{' '}
          {!value && (
            <button type="button" className="ghost" onClick={load}>
              {t('common.retry')}
            </button>
          )}
        </p>
      )}
    </>
  );

  if (embedded) {
    return (
      <section className="push-settings is-embedded" aria-label={t('push.title')}>
        <fieldset className="settings-fields" disabled={busy}>
          {body}
        </fieldset>
      </section>
    );
  }

  return (
    <SettingsSection busy={busy} title={t('push.title')} className="push-settings" actions={saveControls}>
      {body}
    </SettingsSection>
  );
}

export function PushSettingsDialog({ api, onClose: _onClose }: { api: Api; onClose: () => void }) {
  return <PushSettingsPanel api={api} />;
}
