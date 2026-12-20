import { useEffect, useId, useState } from 'react';
import { ApiError, type Api, type PushHeldList, type PushQuietHours, type PushRecord, type PushSettings, type PushStatus } from '../api';
import { t } from '../i18n';
import { isValidLarkProfile } from '../feishu-unified';
import {
  applyNotificationPreset,
  buildPushSettingsSavePayload,
  detectNotificationPreset,
  isValidClockTime,
  normalizeQuietHours,
  NOTIFICATION_PRESET_IDS,
  quietHoursIsValid,
  type NotificationPresetId,
} from '../notifications-config';
import { SettingsSection, usePageDraft } from './PageNavigation';
import { IconChevron } from './icons';

/** Why one push is not out. A code this page does not know reads as a failure. */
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
    case 'push_disabled':
      return t('push.reason.pushDisabled');
    case 'coalesced':
      return t('push.reason.coalesced');
    case 'held_quiet_hours':
      return t('push.reason.quietHours');
    case 'held_cleared':
      return t('push.reason.heldCleared');
    case 'held_overflow':
      return t('push.reason.heldOverflow');
    case 'recipient_missing':
      return t('push.recipientMissing');
    case 'invalid_status':
      return t('push.invalidStatus');
    default:
      return t('push.failed');
  }
}

const RATE_LIMIT_REASONS = new Set(['notice_rate_limit', 'hourly_rate_limit']);

/** One line for a recent push: how it ended, then why, when the why adds something. */
function recordLine(record: PushRecord): string {
  // A push that a limit took is "rate limited" and nothing more. One dropped for another reason is that reason.
  if (record.result === 'dropped') {
    return record.reason && !RATE_LIMIT_REASONS.has(record.reason) ? reason(record.reason) : t('push.dropped');
  }
  const label = t(`push.${record.result}`);
  const why = record.reason ? reason(record.reason) : '';
  return why && why !== label ? `${label} · ${why}` : label;
}

/**
 * Local session push settings panel:
 * - Three one-click presets ("Quiet Steward", "All Realtime", "Web Only")
 * - Optional quiet hours (gracefully compatible with older Daemons without `quietHours`)
 * - The list of what quiet hours held back (a Daemon without quiet hours has none, and the section stays away)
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
  const [records, setRecords] = useState<PushStatus['records'] | null>(null);
  const [recordError, setRecordError] = useState('');
  const [held, setHeld] = useState<PushHeldList | null>(null);
  const [heldSupported, setHeldSupported] = useState(true);
  const [heldExpanded, setHeldExpanded] = useState(false);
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

  /** The held list is a separate endpoint; a Daemon without quiet hours answers 404 and the section stays away. */
  const loadHeld = () => {
    void api
      .pushHeld()
      .then(setHeld)
      .catch((e) => {
        if (e instanceof ApiError && e.status === 404) setHeldSupported(false);
      });
  };

  useEffect(() => {
    load();
    loadHeld();
  }, [api]);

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

  const quietHours = normalizeQuietHours(value?.quietHours);
  const quietHoursValid = quietHoursIsValid(quietHours);
  const profileValid = isValidLarkProfile(value?.profile);
  const activePreset = value ? detectNotificationPreset(value) : null;
  const last = status?.records[0];

  const applyPreset = (preset: NotificationPresetId) => {
    if (!value || busy) return;
    const next = applyNotificationPreset(value, preset, {
      includeQuietHours: serverHadQuietHours || value.quietHours !== undefined || preset === 'quiet_steward',
    });
    if (next.quietHours !== undefined) setQuietHoursTouched(true);
    setQuietHoursNotice('');
    setValue(next);
  };

  const updateQuietHours = (patch: Partial<PushQuietHours>) => {
    if (!value || busy) return;
    setQuietHoursTouched(true);
    setQuietHoursNotice('');
    setValue({
      ...value,
      quietHours: {
        ...normalizeQuietHours(value.quietHours),
        ...patch,
      },
    });
  };

  const adoptSaved = (next: PushSettings) => {
    setValue(next);
    setSaved(JSON.stringify(next));
    setServerHadQuietHours(next.quietHours !== undefined);
    setQuietHoursTouched(false);
  };

  /**
   * Writes the draft and adopts what the daemon read back. Save and Send a test both come through
   * here, so a daemon that did not keep the quiet hours the draft asked for is said either way.
   */
  const saveDraft = async (draft: PushSettings) => {
    const payload = buildPushSettingsSavePayload(draft, quietHoursTouched);
    const next = await api.savePushSettings(payload);
    adoptSaved(next);
    if (payload.quietHours?.enabled === true && next.quietHours === undefined) {
      setQuietHoursNotice(t('push.quietHoursUnsupported'));
    }
    return next;
  };

  const save = async () => {
    if (!value || busy || !quietHoursValid || !profileValid) return;
    setBusy(true);
    setError('');
    setSavedNotice(false);
    setQuietHoursNotice('');
    try {
      await saveDraft(value);
      setSavedNotice(true);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const sendTest = () => {
    if (!value || busy || !quietHoursValid || !profileValid) return;
    setBusy(true);
    setError('');
    setTested(false);
    void saveDraft(value)
      .then(() => api.testPush())
      .then(() => {
        setTested(true);
        return api.pushStatus();
      })
      .then((s) => {
        setStatus(s);
        if (expanded) loadRecords();
        loadHeld();
      })
      .catch((e) => setError(String(e)))
      .finally(() => setBusy(false));
  };

  /** Forgets what quiet hours held back. What was still waiting there is not sent after all. */
  const clearHeld = async () => {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      setHeld(await api.clearPushHeld());
      setStatus(await api.pushStatus());
      if (expanded) loadRecords();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const saveControls = (
    <div className="push-save-controls">
      <span role="status">{savedNotice && value && !dirty ? t('settings.saved') : ''}</span>
      <button
        type="button"
        className="primary"
        disabled={!value || busy || !quietHoursValid || !profileValid}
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
                  <label className="personal-setting-line push-profile-row">
                    <span>
                      {t('push.profile')}
                      <small className={profileValid ? '' : 'personal-warning'}>
                        {profileValid ? t('push.profileHint') : t('lark.profileInvalid')}
                      </small>
                    </span>
                    <input
                      value={value.profile ?? ''}
                      maxLength={100}
                      placeholder={t('lark.profilePlaceholder')}
                      aria-label={t('push.profile')}
                      aria-invalid={!profileValid}
                      autoComplete="off"
                      spellCheck={false}
                      disabled={busy}
                      onChange={(e) => setValue({ ...value, profile: e.target.value })}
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
                    {quietHours.start} – {quietHours.end}
                    {quietHours.timeZone ? ` · ${quietHours.timeZone}` : ''}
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
                    aria-invalid={!isValidClockTime(quietHours.start) || quietHours.start === quietHours.end}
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
                    aria-invalid={!isValidClockTime(quietHours.end) || quietHours.start === quietHours.end}
                    disabled={busy}
                    onChange={(e) => updateQuietHours({ end: e.target.value })}
                  />
                </label>
              </div>
            )}
            {!quietHoursValid && (
              <p className="personal-warning" role="alert" data-testid="push-quiet-hours-invalid">
                {t('push.quietHoursSameTime')}
              </p>
            )}
            {quietHoursNotice && (
              <p className="loopx-notify-note" data-testid="push-quiet-hours-notice">
                {quietHoursNotice}
              </p>
            )}
          </div>

          {heldSupported && held && (
            <div className="push-held-section" data-testid="push-held-section">
              <div className="push-held-head">
                <button
                  type="button"
                  className="text-btn"
                  aria-expanded={heldExpanded}
                  onClick={() => {
                    if (!heldExpanded) loadHeld();
                    setHeldExpanded(!heldExpanded);
                  }}
                >
                  {held.count > 0 ? t('push.heldTitle', held.count) : t('push.heldLabel')}
                  <IconChevron size={12} open={heldExpanded} />
                </button>
                {held.count > 0 && (
                  <button
                    type="button"
                    className="ghost"
                    data-testid="push-held-clear"
                    disabled={busy}
                    onClick={() => void clearHeld()}
                  >
                    {t('push.heldClear')}
                  </button>
                )}
              </div>
              {heldExpanded && (
                <div className="push-records push-held-records">
                  {held.held.length === 0 ? (
                    <p>{t('push.heldEmpty')}</p>
                  ) : (
                    held.held.map((item) => (
                      <div key={item.key}>
                        <time>{new Date(item.at).toLocaleString()}</time>
                        <span>{item.title || item.kind}</span>
                        {item.summary && <span className="push-held-summary">{item.summary}</span>}
                        <span>{item.released ? t('push.heldReleased') : t('push.reason.quietHours')}</span>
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
                ? `${new Date(last.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} ${t(`push.${last.result}`)}`
                : t('push.none')}
              <IconChevron size={12} open={expanded} />
            </button>
            <div className="settings-actions-inline">
              <button type="button" className="ghost" disabled={busy || !quietHoursValid || !profileValid} onClick={sendTest}>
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
                  <span className={record.result === 'failed' ? 'personal-warning' : ''}>{recordLine(record)}</span>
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
