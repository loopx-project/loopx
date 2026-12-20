import { useCallback, useEffect, useRef, useState } from 'react';
import type { AgentInfo, Api, FeishuRecord, FeishuSettings, FeishuStatus, FeishuTopicChat } from '../api';
import { t } from '../i18n';
import { copyText } from '../clipboard';
import { useIsCompact } from '../hooks';
import { feishuLine, feishuLoginPending, feishuReason, feishuResult, feishuSetupCopy, type FeishuSetupKind } from '../feishu';
import {
  addQuickTriggerPhrase,
  addTopicChat,
  MAX_QUICK_TRIGGER_PHRASES,
  MAX_TOPIC_CHATS,
  normalizeQuickTriggers,
  quickTriggerPhraseIssue,
  removeQuickTriggerPhrase,
  topicChatIssue,
  withQuickTriggersEnabled,
  type QuickTriggerPhraseIssue,
  type TopicChatIssue,
} from '../feishu-unified';
import { usePageDraft } from './PageNavigation';
import { DirectoryPicker } from './DirectoryPicker';
import { AgentPicker } from './Pickers';
import { IconChevron, IconClose, IconCopy, IconFolder, IconPlus } from './icons';

/** How often the page looks at the setup while the authorization link is out: often enough to feel
 * instant, rarely enough not to nag the daemon. */
const SETUP_POLL_MS = 1500;

function recordSummary(record: FeishuRecord): string {
  return `${t(`feishu.dir.${record.direction}`)} · ${feishuResult(record.result)}`;
}

/** The pane that pairs the machine with Feishu — a new bot, or the owner's own identity — via a
 * link out to the app, then a watch until the scan lands. */
function SetupPane({ api, status, kind, onStatus }: { api: Api; status: FeishuStatus | null; kind: FeishuSetupKind; onStatus: (next: FeishuStatus) => void }) {
  const compact = useIsCompact();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const copy = feishuSetupCopy(kind);
  const setup = status?.setup;
  const waiting = setup?.state === 'waiting';
  const start = () => {
    if (busy) return;
    setBusy(true); setError('');
    void (kind === 'login' ? api.startFeishuLogin() : api.startFeishuSetup()).then(onStatus).catch(e => setError(e instanceof Error ? e.message : String(e))).finally(() => setBusy(false));
  };
  const cancel = () => {
    if (busy) return;
    setBusy(true); setError('');
    void api.cancelFeishuSetup().then(onStatus).catch(e => setError(e instanceof Error ? e.message : String(e))).finally(() => setBusy(false));
  };
  const failed = setup?.state === 'failed';
  const url = setup?.url ?? null;
  // The sign-in pane only appears while it is out or failed, so its button is always the retry;
  // the create pane offers the first start too.
  const showStart = kind === 'create' || failed;
  return <div className="feishu-setup">
    <p className="settings-hint">{copy.hint}</p>
    {status && !status.cli && <p className="personal-warning" role="alert">{t('feishu.cliMissing')}</p>}
    {failed && <p className="personal-warning" role="alert">{copy.failed}{setup?.reason && ` · ${feishuReason(setup.reason) ?? setup.reason}`}</p>}
    {waiting && url && <div className="feishu-setup-waiting">
      <p className="settings-hint">{copy.waiting}</p>
      {compact
        ? <a className="primary feishu-open" href={url} target="_blank" rel="noreferrer">{t('feishu.openInFeishu')}</a>
        : <a className="feishu-link" href={url} target="_blank" rel="noreferrer">{url}</a>}
      <div className="feishu-setup-actions">
        {!compact && <CopyLink url={url} />}
        <button className="ghost" disabled={busy} onClick={cancel}>{t(kind === 'login' ? 'feishu.cancelLogin' : 'feishu.cancelSetup')}</button>
      </div>
    </div>}
    {showStart && !waiting && <button className="primary" disabled={busy} onClick={start}>{t(kind === 'login' ? 'common.retry' : busy ? 'feishu.creating' : failed ? 'common.retry' : 'feishu.create')}</button>}
    {error && <p className="panel-error" role="alert">{error}</p>}
  </div>;
}

function CopyLink({ url }: { url: string }) {
  const [copied, setCopied] = useState(false);
  return <button className="ghost" onClick={() => { void copyText(url).then(ok => { if (ok) { setCopied(true); window.setTimeout(() => setCopied(false), 1500); } }); }}>
    {t(copied ? 'common.copied' : 'common.copy')}
  </button>;
}

function quickIssueText(issue: Exclude<QuickTriggerPhraseIssue, null | 'empty'>): string {
  switch (issue) {
    case 'duplicate': return t('feishu.quickTriggers.duplicate');
    case 'too-long': return t('feishu.quickTriggers.tooLong');
    case 'limit': return t('feishu.quickTriggers.limit', MAX_QUICK_TRIGGER_PHRASES);
  }
}

function topicIssueText(issue: Exclude<TopicChatIssue, null | 'empty'>): string {
  switch (issue) {
    case 'invalid-chat-id': return t('feishu.topicChats.invalidChatId');
    case 'duplicate': return t('feishu.topicChats.duplicate');
    case 'limit': return t('feishu.topicChats.limit', MAX_TOPIC_CHATS);
    case 'name-too-long': return t('feishu.topicChats.nameTooLong');
  }
}

/** Owner-managed phrases that start an isolated conversation instead of continuing the active thread. */
function QuickTriggersEditor({ value, disabled, onChange }: {
  value: FeishuSettings;
  disabled: boolean;
  onChange: (next: FeishuSettings) => void;
}) {
  const current = normalizeQuickTriggers(value.quickTriggers);
  const [phrase, setPhrase] = useState('');
  const issue = phrase.trim() ? quickTriggerPhraseIssue(current.phrases, phrase) : null;
  const shownIssue = issue && issue !== 'empty' ? quickIssueText(issue) : '';
  const updatePhrases = (phrases: string[]) => onChange({ ...value, quickTriggers: { ...current, phrases } });
  const add = () => {
    const phrases = addQuickTriggerPhrase(current.phrases, phrase);
    if (!phrases) return;
    updatePhrases(phrases);
    setPhrase('');
  };
  return <div className="feishu-policy-block" data-testid="feishu-quick-triggers">
    <div className="personal-setting-line">
      <span>{t('feishu.quickTriggers.title')}<small>{t('feishu.quickTriggers.hint')}</small></span>
      <button
        type="button"
        className="personal-switch"
        role="switch"
        aria-label={t('feishu.quickTriggers.title')}
        aria-checked={current.enabled}
        disabled={disabled}
        onClick={() => onChange({ ...value, quickTriggers: withQuickTriggersEnabled(value.quickTriggers, !current.enabled) })}
      ><span /></button>
    </div>
    {current.enabled && <div className="feishu-policy-body">
      {current.phrases.length > 0 && <div className="feishu-chips" role="list" aria-label={t('feishu.quickTriggers.title')}>
        {current.phrases.map(item => <span className="feishu-chip" role="listitem" key={item}>
          <span>{item}</span>
          <button
            type="button"
            className="feishu-chip-remove"
            aria-label={t('feishu.quickTriggers.remove', item)}
            disabled={disabled}
            onClick={() => updatePhrases(removeQuickTriggerPhrase(current.phrases, item))}
          ><IconClose size={12} /></button>
        </span>)}
      </div>}
      <div className="feishu-add-row">
        <input
          value={phrase}
          maxLength={64}
          aria-label={t('feishu.quickTriggers.placeholder')}
          placeholder={t('feishu.quickTriggers.placeholder')}
          disabled={disabled}
          onChange={event => setPhrase(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); add(); } }}
        />
        <button type="button" className="ghost" disabled={disabled || issue !== null || !phrase.trim()} onClick={add}>
          <IconPlus size={13} />{t('feishu.quickTriggers.add')}
        </button>
      </div>
      {shownIssue && <p className="personal-warning feishu-policy-error" role="alert">{shownIssue}</p>}
    </div>}
  </div>;
}

/** Explicit chat allowlist for native topic groups. `/topics` can enroll the same chat from Lark. */
function TopicChatsEditor({ value, disabled, onChange }: {
  value: FeishuSettings;
  disabled: boolean;
  onChange: (next: FeishuSettings) => void;
}) {
  const chats = Array.isArray(value.topicChats) ? value.topicChats : [];
  const [chatId, setChatId] = useState('');
  const [name, setName] = useState('');
  const issue = chatId.trim() || name.trim() ? topicChatIssue(chats, chatId, name) : null;
  const shownIssue = issue && issue !== 'empty' ? topicIssueText(issue) : '';
  const add = () => {
    const next = addTopicChat(chats, { chatId, name, requireMention: false });
    if (!next) return;
    onChange({ ...value, topicChats: next });
    setChatId(''); setName('');
  };
  const updateChat = (id: string, patch: Partial<FeishuTopicChat>) => {
    onChange({ ...value, topicChats: chats.map(chat => chat.chatId === id ? { ...chat, ...patch } : chat) });
  };
  return <div className="feishu-policy-block" data-testid="feishu-topic-chats">
    <div className="personal-setting-line">
      <span>{t('feishu.topicChats.title')}<small>{t('feishu.topicChats.hint')}</small></span>
    </div>
    <div className="feishu-policy-body">
      {chats.length === 0 && <p className="feishu-policy-empty">{t('feishu.topicChats.empty')}</p>}
      {chats.length > 0 && <div className="feishu-topic-list">
        {chats.map(chat => {
          const label = chat.name || chat.chatId;
          return <div className="feishu-topic-row" key={chat.chatId} data-topic-chat={chat.chatId}>
            <span className="feishu-topic-name">
              <strong>{label}</strong>
              {chat.name && <code>{chat.chatId}</code>}
            </span>
            <button
              type="button"
              className="personal-switch"
              role="switch"
              aria-label={t('feishu.topicChats.requireMentionFor', label)}
              aria-checked={chat.requireMention === true}
              disabled={disabled}
              onClick={() => updateChat(chat.chatId, { requireMention: chat.requireMention !== true })}
            ><span /></button>
            <button
              type="button"
              className="lark-remove"
              aria-label={t('feishu.topicChats.remove', label)}
              disabled={disabled}
              onClick={() => onChange({ ...value, topicChats: chats.filter(item => item.chatId !== chat.chatId) })}
            ><IconClose size={13} /></button>
          </div>;
        })}
      </div>}
      <div className="feishu-add-row feishu-topic-add">
        <input
          value={chatId}
          maxLength={100}
          aria-label={t('feishu.topicChats.chatId')}
          placeholder={t('feishu.topicChats.chatIdPlaceholder')}
          spellCheck={false}
          disabled={disabled}
          onChange={event => setChatId(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); add(); } }}
        />
        <input
          value={name}
          maxLength={100}
          aria-label={t('feishu.topicChats.name')}
          placeholder={t('feishu.topicChats.namePlaceholder')}
          disabled={disabled}
          onChange={event => setName(event.target.value)}
          onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); add(); } }}
        />
        <button type="button" className="ghost" disabled={disabled || issue !== null || !chatId.trim()} onClick={add}>
          <IconPlus size={13} />{t('feishu.topicChats.add')}
        </button>
      </div>
      {shownIssue && <p className="personal-warning feishu-policy-error" role="alert">{shownIssue}</p>}
    </div>
  </div>;
}

/** The Workbench's own Feishu private chat bot: pairing, the owner's identity, the agent and the directory. */
export function FeishuSettingsDialog({
  api,
  agents,
  onSaved,
}: {
  api: Api;
  agents: AgentInfo[];
  /** Lets the unified page refresh its conflict roles after a save. */
  onSaved?: (next: FeishuSettings) => void;
}) {
  const [value, setValue] = useState<FeishuSettings | null>(null);
  const [status, setStatus] = useState<FeishuStatus | null>(null);
  const [roots, setRoots] = useState<string[] | null>(null);
  const [picking, setPicking] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [records, setRecords] = useState<FeishuRecord[] | null>(null);
  const [recordError, setRecordError] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [tested, setTested] = useState(false);
  const [saved, setSaved] = useState('');
  const [savedNotice, setSavedNotice] = useState(false);
  const [quickUnsupported, setQuickUnsupported] = useState(false);
  const [topicsUnsupported, setTopicsUnsupported] = useState(false);
  const asked = useRef(0);
  usePageDraft(value !== null && JSON.stringify(value) !== saved, busy);
  const configured = status?.configured ?? false;

  const loadSettings = useCallback(() => {
    const ticket = ++asked.current;
    return api.feishuSettings().then(next => { if (ticket === asked.current) { setValue(next); setSaved(JSON.stringify(next)); } return next; });
  }, [api]);
  const load = useCallback(() => {
    const ticket = ++asked.current;
    setError('');
    void Promise.all([api.feishuSettings(), api.feishuStatus()]).then(([nextValue, nextStatus]) => {
      if (ticket !== asked.current) return;
      setValue(nextValue); setSaved(JSON.stringify(nextValue)); setStatus(nextStatus);
      setQuickUnsupported(false); setTopicsUnsupported(false);
    }).catch(e => { if (ticket === asked.current) setError(e instanceof Error ? e.message : String(e)); });
  }, [api]);
  useEffect(load, [load]);
  // The directory picker reads the same roots the personal settings do; it only ever picks, never edits them.
  useEffect(() => { void api.workdirs().then(v => setRoots(v.workdirs)).catch(() => setRoots([])); }, [api]);

  // Until someone is bound, the first message to the bot is what offers the binding; keep looking for it.
  const waitingForOwner = Boolean(value && !value.owner && status?.configured);
  useEffect(() => {
    if (!waitingForOwner) return;
    const timer = window.setInterval(() => {
      void api.feishuStatus(true).then(next => setStatus(current => current && current.pendingOwner === next.pendingOwner ? current : { ...(current ?? next), pendingOwner: next.pendingOwner })).catch(() => undefined);
    }, SETUP_POLL_MS * 2);
    return () => window.clearInterval(timer);
  }, [api, waitingForOwner]);

  // A pairing that just landed: a bot creation may fill any setting, so the draft only gives way
  // when it holds no unsaved edits; a sign-in wrote exactly one thing — take just the owner.
  const adoptOwner = useCallback((next: FeishuSettings) => {
    setValue(current => ({ ...(current ?? next), owner: next.owner }));
    setSaved(prev => JSON.stringify({ ...(prev ? JSON.parse(prev) : next), owner: next.owner }));
  }, []);
  const adoptDone = useCallback((next: FeishuStatus) => {
    if (next.setup.kind === 'login') void api.feishuSettings().then(adoptOwner).catch(() => undefined);
    else void loadSettings().then(nextValue => setValue(current => JSON.stringify(current) === saved ? nextValue : current));
  }, [api, adoptOwner, loadSettings, saved]);
  const onStatus = useCallback((next: FeishuStatus) => {
    setStatus(next);
    if (next.setup.state === 'done') adoptDone(next);
  }, [adoptDone]);

  // While an authorization link is out, watch for the scan landing — here or in a page opened before.
  // The last good status stays on screen across a failed poll, so a hiccup never reads as "gone".
  useEffect(() => {
    if (status?.setup.state !== 'waiting') return;
    const timer = window.setInterval(() => {
      void api.feishuStatus().then(next => {
        setStatus(current => !current || current.setup.state === 'waiting' || next.setup.state !== 'waiting' ? next : current);
        if (next.setup.state === 'done') adoptDone(next);
      }).catch(() => undefined);
    }, SETUP_POLL_MS);
    return () => window.clearInterval(timer);
  }, [api, status?.setup.state, adoptDone]);

  const loadRecords = () => {
    setRecords(null); setRecordError('');
    void api.feishuStatus(true).then(s => setRecords(s.records)).catch(e => setRecordError(e instanceof Error ? e.message : String(e)));
  };
  const last = status?.records[0];
  const line = feishuLine(status);
  const loginOut = feishuLoginPending(status);
  const [loginStarting, setLoginStarting] = useState(false);
  const startLogin = useCallback(() => {
    if (loginStarting) return;
    setLoginStarting(true); setError('');
    void api.startFeishuLogin().then(onStatus).catch(e => setError(e instanceof Error ? e.message : String(e))).finally(() => setLoginStarting(false));
  }, [api, loginStarting, onStatus]);
  const save = async (patch?: Partial<FeishuSettings>) => {
    if (!value || busy) return;
    setBusy(true); setError(''); setSavedNotice(false);
    try {
      const draft = { ...value, ...patch };
      const next = await api.saveFeishuSettings(draft);
      const droppedQuickTriggers = draft.quickTriggers !== undefined && next.quickTriggers == null;
      const droppedTopicChats = draft.topicChats !== undefined && next.topicChats == null;
      if (droppedQuickTriggers) setQuickUnsupported(true);
      else if (next.quickTriggers != null) setQuickUnsupported(false);
      if (droppedTopicChats) setTopicsUnsupported(true);
      else if (next.topicChats != null) setTopicsUnsupported(false);
      setValue(next); setSaved(JSON.stringify(next)); setSavedNotice(true);
      onSaved?.(next);
      // The line beside the switch should follow the switch: a channel just turned on is connecting.
      setStatus(await api.feishuStatus());
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  };
  if (picking && roots) return <DirectoryPicker api={api} allowedOnly roots={roots} selected={value?.cwd ?? ''} machine=""
    onRootsChange={() => {}} onManageRoots={() => {}} onSelect={cwd => value && setValue({ ...value, cwd })} onClose={() => setPicking(false)} />;
  const saveActions = configured ? (
    <div className="push-save-controls">
      <span role="status">{savedNotice && value && JSON.stringify(value) === saved ? t('settings.saved') : ''}</span>
      <button type="button" className="primary" disabled={!value || busy} onClick={() => void save()}>{t(busy ? 'general.saving' : 'personal.save')}</button>
    </div>
  ) : null;

  const content = (
    <>
      {!value && !error && <p>{t('common.loading')}</p>}
      {value && !configured && <SetupPane api={api} status={status} kind="create" onStatus={onStatus} />}
      {value && configured && <>
        <div className="personal-setting-line">
          <span>{t('feishu.enabled')}<small className={line?.warn ? 'personal-warning' : ''}>{status ? line?.text ?? '' : t('common.loading')}</small></span>
          <button type="button" className="personal-switch" role="switch" aria-label={t('feishu.enabled')} aria-checked={value.enabled} disabled={busy} onClick={() => setValue({ ...value, enabled: !value.enabled })}><span /></button>
        </div>
        <div className="personal-setting-line feishu-owner-line">
          <span>{t('feishu.owner')}</span>
          <div className="feishu-owner">
            <div className="feishu-owner-main">
              {value.owner
                ? <button type="button" className="text-btn" disabled={busy || loginStarting || loginOut} onClick={startLogin}>{t('feishu.rescan')}</button>
                : <button type="button" className="primary" disabled={busy || loginStarting || loginOut || !status} onClick={startLogin}>{t('feishu.scanIdentity')}</button>}
              <input value={value.owner} placeholder={t('feishu.ownerPlaceholder')} aria-label={t('feishu.owner')} spellCheck={false} disabled={busy} onChange={e => setValue({ ...value, owner: e.target.value })} />
            </div>
            {!value.owner && status && <div className="feishu-owner-alt">
              <small>{t(status.pendingOwner ? 'feishu.pendingOwnerHint' : 'feishu.ownerEmptyHint')}</small>
              {status.pendingOwner && <button type="button" className="ghost" disabled={busy} onClick={() => void save({ owner: status.pendingOwner! })}>{t('feishu.bindOwner')}</button>}
            </div>}
          </div>
        </div>
        {loginOut && <SetupPane api={api} status={status} kind="login" onStatus={onStatus} />}
        <div className="personal-setting-line"><span>{t('personal.agent')}</span>
          <AgentPicker api={api} agents={agents} value={value.agent} onChange={agent => setValue({ ...value, agent })} />
        </div>
        <div className="personal-setting-line"><span>{t('personal.directory')}</span>
          <button type="button" className="context-btn personal-directory" disabled={!roots} onClick={() => setPicking(true)}><IconFolder size={16} />{value.cwd || t('personal.chooseDirectory')}</button>
        </div>
        <div className="personal-setting-line">
          <span>{t('feishu.echoWeb')}<small>{t('feishu.echoWebHint')}</small></span>
          <button type="button" className="personal-switch" role="switch" aria-label={t('feishu.echoWeb')} aria-checked={value.echoWeb} disabled={busy} onClick={() => setValue({ ...value, echoWeb: !value.echoWeb })}><span /></button>
        </div>
        {(quickUnsupported || topicsUnsupported) && <p className="personal-warning feishu-policy-unsupported" role="status">{t('feishu.policyUnsupported')}</p>}
        <div className="feishu-policy-group">
          <QuickTriggersEditor value={value} disabled={busy || quickUnsupported} onChange={setValue} />
          <TopicChatsEditor value={value} disabled={busy || topicsUnsupported} onChange={setValue} />
        </div>
        <div className="push-bottom feishu-bottom">
          <button type="button" className="text-btn" aria-expanded={expanded} onClick={() => { if (!expanded) loadRecords(); setExpanded(!expanded); }}>
            {t('feishu.recent')} {last ? `${new Date(last.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })} ${recordSummary(last)}` : t('feishu.none')}
            {status && status.dropped > 0 && ` · ${t('feishu.droppedCount', status.dropped)}`}<IconChevron size={12} open={expanded} />
          </button>
          <div className="settings-actions-inline">
            <button type="button" className="ghost" disabled={busy || !status?.botReady} onClick={() => { setBusy(true); setError(''); setTested(false); void api.testFeishu().then(() => { setTested(true); return api.feishuStatus(); }).then(s => { setStatus(s); if (expanded) loadRecords(); }).catch(e => setError(e instanceof Error ? e.message : String(e))).finally(() => setBusy(false)); }}>{t('feishu.test')}</button>
            {saveActions}
          </div>
        </div>
        {tested && <p className="push-test-result" role="status">{t('feishu.testSent')}</p>}
        {expanded && <div className="push-records feishu-records">
          {!records && !recordError && <p>{t('common.loading')}</p>}
          {recordError && <p role="alert">{recordError} <button type="button" className="ghost" onClick={loadRecords}>{t('common.retry')}</button></p>}
          {records?.length === 0 && <p>{t('feishu.none')}</p>}
          {records?.map(record => <div key={record.key}>
            <time>{new Date(record.at).toLocaleString()}</time>
            <span className="feishu-dir">{t(`feishu.dir.${record.direction}`)}</span>
            <span className="feishu-record-title">{record.title || t('feishu.test')}</span>
            <span className={record.result === 'failed' || record.result === 'dropped' ? 'personal-warning' : ''}>{feishuResult(record.result)}{record.reason && ` · ${feishuReason(record.reason) ?? record.reason}`}</span>
          </div>)}
        </div>}
      </>}
      {error && <p className="panel-error" role="alert">{error} {!value && <button type="button" className="ghost" onClick={load}>{t('common.retry')}</button>}</p>}
    </>
  );

  return (
    <section className="feishu-settings push-settings is-embedded" aria-label={t('feishu.title')}>
      <fieldset className="settings-fields" disabled={busy}>
        {content}
      </fieldset>
    </section>
  );
}
