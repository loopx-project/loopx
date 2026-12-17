import { useEffect, useRef, useState } from 'react';
import { copyText } from '../clipboard';
import { t } from '../i18n';
import { SettingsSection } from './PageNavigation';
import { ResumeLocalLogin } from './LinkLoginNotice';
import {
  canImportLocalLogin, localLoginCandidate, savedLocalLogin, createLoginLink, fetchAuthKind, listLoginLinks, loginLinkUrl, revokeLoginLink,
  AuthKindError, type AuthKind, type IssuedLink,
} from '../link-auth';

const loginFiles = ['~/.local/state/loopx-workbench/.env', '~/.local/state/loochat-workbench/.env'];

/** What the daemon said about the login links, or why it said nothing. */
type LinksState = { links: IssuedLink[]; error: string | null; busy: boolean };

const day = (iso: string): string => {
  const at = Date.parse(iso);
  return Number.isFinite(at) ? new Date(at).toLocaleDateString() : iso;
};

/**
 * Settings > Access: what this device logged in with, and the keys to this Workbench. A link token
 * arrives through a link and runs out; the permanent token is the one that does not. Filling it in
 * here replaces the link on this device at once. Links are made and revoked here too — the daemon
 * lets only the permanent token do either.
 */
export function AccessSettings({ token, auth, loading, localView, onReplaced }: {
  localView: boolean;
  token: string;
  auth: AuthKind | null;
  loading?: boolean;
  /** Called with a token the daemon just accepted as the permanent one. */
  onReplaced: (token: string) => void;
}) {
  const [value, setValue] = useState('');
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ok, setOk] = useState(false);
  const [links, setLinks] = useState<LinksState>({ links: [], error: null, busy: false });
  const [issued, setIssued] = useState<{ url: string; record: IssuedLink } | null>(null);
  const [copied, setCopied] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const [pathCopied, setPathCopied] = useState<{ file: string; ok: boolean } | null>(null);
  const [manual, setManual] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const local = localView && typeof location !== 'undefined' && canImportLocalLogin(location.origin);
  const canResume = local && auth?.kind === 'link' && !manual && Boolean(savedLocalLogin(token));

  useEffect(() => {
    setChecking(false);
    setPathCopied(null);
    setManual(false);
    setError(null);
    setValue('');
    setIssued(null);
    setLinks({ links: [], error: null, busy: false });
    return () => {
      pending.current?.abort();
      pending.current = null;
    };
  }, [token, local, auth?.kind]);

  useEffect(() => {
    if (pathCopied === null) return;
    const timer = setTimeout(() => setPathCopied(null), 2000);
    return () => clearTimeout(timer);
  }, [pathCopied]);

  const reload = () => {
    // Only the permanent token may read this list; asking with a link would be answered 403, and
    // that is not an error to show — the link section says why it stays empty instead.
    if (auth?.kind !== 'permanent') return;
    setLinks(state => ({ ...state, busy: true }));
    void listLoginLinks(token)
      .then(list => setLinks({ links: list, error: null, busy: false }))
      .catch(cause => setLinks({ links: [], error: cause instanceof Error ? cause.message : String(cause), busy: false }));
  };
  useEffect(reload, [token, auth?.kind, local]);

  const check = async (file?: File) => {
    if (auth?.kind !== 'link' || pending.current || (file ? !local : !value.trim())) return;
    const request = new AbortController();
    pending.current = request;
    const timer = setTimeout(() => {
      if (pending.current !== request) return;
      pending.current = null;
      request.abort();
      setChecking(false);
      setError(t('access.unreachable'));
    }, 15_000);
    setChecking(true); setError(null); setOk(false);
    try {
      const candidate = file ? await localLoginCandidate(file).catch(() => null) : value.trim();
      if (request.signal.aborted) return;
      if (!candidate) { setError(t('access.invalidFile')); return; }
      const kind = await fetchAuthKind(candidate, request.signal);
      if (request.signal.aborted) return;
      if (kind.kind !== 'permanent') { setError(t('access.notPermanent')); return; }
      onReplaced(candidate);
      setOk(true); setValue('');
    } catch (cause) {
      if (!request.signal.aborted) setError(cause instanceof AuthKindError && cause.reason !== 'unreachable'
        ? t('access.badToken') : t('access.unreachable'));
    } finally {
      clearTimeout(timer);
      if (pending.current === request) {
        pending.current = null;
        setChecking(false);
      }
    }
  };

  const make = async () => {
    if (links.busy) return;
    setLinks(state => ({ ...state, busy: true }));
    try {
      const made = await createLoginLink(token);
      setIssued({ url: loginLinkUrl(made.token), record: made.record });
      setCopied(false);
      reload();
    } catch (cause) {
      setLinks({ links: [], error: cause instanceof Error ? cause.message : String(cause), busy: false });
    }
  };

  const revoke = async (id: string) => {
    if (links.busy) return;
    setLinks(state => ({ ...state, busy: true }));
    try {
      await revokeLoginLink(token, id);
      reload();
    } catch (cause) {
      setLinks({ links: [], error: cause instanceof Error ? cause.message : String(cause), busy: false });
    }
  };

  const copy = async () => {
    if (!issued) return;
    try {
      await navigator.clipboard.writeText(issued.url);
      setCopied(true);
    } catch {
      // Selection still works; the field below can be copied by hand.
    }
  };

  return <SettingsSection title={t('access.title')} hint={t('access.hint')} className="access-settings" busy={links.busy}>
    <div className="access-block">
      <h3>{t('access.current')}</h3>
      {auth === null ? <p role="status" className="access-quiet">{loading ? t('access.verifying') : t('access.currentUnknown')}</p> : auth.kind === 'permanent'
        ? <p className="access-quiet">{t('access.currentPermanent')}</p>
        : <p className="access-quiet">{t('access.currentLink', day(auth.expiresAt))}</p>}
      {ok && auth?.kind === 'permanent' && <p role="status" className="access-ok">{t('access.replaced')}</p>}
    </div>

    {canResume ? <div className="access-block">
      <ResumeLocalLogin token={token} className="primary" onReplaced={onReplaced}
        onFailure={() => { setManual(true); setError(t('access.savedUnavailable')); }} />
      <p><button type="button" className="text-btn" onClick={() => setManual(true)}>{t('access.otherLogin')}</button></p>
    </div> : auth?.kind === 'link' ? <div className="access-block">
      {local && <div className="access-local">
        <h3>{t('access.localTitle')}</h3>
        <input hidden type="file" ref={picker} disabled={checking} onChange={event => {
          const file = event.currentTarget.files?.[0];
          event.currentTarget.value = '';
          if (file) void check(file);
        }} />
        <button type="button" className="primary" disabled={checking} onClick={() => picker.current?.click()}>
          {t('access.selectFile')}
        </button>
        <p className="access-quiet">{t('access.localHint')}</p>
        <details className="access-location">
          <summary>{t('access.defaultPath')}</summary>
          {loginFiles.map(file => <div key={file} className="access-file-path">
            <code>{file}</code>
            <button type="button" className="text-btn" onClick={async () => setPathCopied({ file, ok: await copyText(file) })}>
              {pathCopied?.file !== file ? t('access.copyPath') : pathCopied.ok ? t('access.copied') : t('plan.copyFailed')}
            </button>
          </div>)}
          <p className="access-quiet">{t('access.findFile')}</p>
        </details>
      </div>}
      <h3>{t('access.fillPermanent')}</h3>
      <form className="access-token-form" onSubmit={event => { event.preventDefault(); void check(); }}>
        <input disabled={checking} type="password" autoComplete="current-password" placeholder={t('access.permanentPlaceholder')}
          value={value} aria-label={t('access.fillPermanent')} onChange={e => { setValue(e.target.value); setError(null); setOk(false); }} />
        <button type="submit" className="primary" disabled={!value.trim() || checking}>{t('access.replace')}</button>
      </form>
      {error ? <p role="alert" className="access-error">{error}</p> : null}
      {checking && <p role="status" className="access-quiet">{t('access.verifying')}</p>}
    </div> : null}

    {auth?.kind === 'permanent' && <div className="access-block">
      <h3>{t('access.links')}</h3>
      <button type="button" className="ghost" onClick={() => void make()}>{t('access.newLink')}</button>
      {issued ? <div className="access-issued">
        <input readOnly value={issued.url} aria-label={t('access.linkAddress')} onFocus={event => event.currentTarget.select()} />
        <button type="button" onClick={() => void copy()}>{copied ? t('access.copied') : t('access.copy')}</button>
        <p className="access-quiet">{t('access.issuedHint', day(issued.record.expiresAt))}</p>
      </div> : null}
      {links.error ? <p role="alert" className="access-error">{links.error}</p> : null}
      {links.links.length ? <ul className="access-links">
        {links.links.map(link => <li key={link.id} className={link.revokedAt ? 'revoked' : link.expiresAt && Date.parse(link.expiresAt) <= Date.now() ? 'expired' : ''}>
          <span>{t('access.linkRow', day(link.createdAt), day(link.expiresAt))}</span>
          {link.lastUsedAt ? <span className="access-quiet">{t('access.lastUsed', day(link.lastUsedAt))}</span> : null}
          {link.revokedAt ? <span className="access-quiet">{t('access.revoked')}</span>
            : <button type="button" className="ghost danger" disabled={links.busy} onClick={() => void revoke(link.id)}>{t('access.revoke')}</button>}
        </li>)}
      </ul> : !links.error ? <p className="access-quiet">{t('access.noLinks')}</p> : null}
    </div>}

    {auth?.kind === 'link' && <details className="access-help">
      <summary>{t('access.wherePermanent')}</summary>
      <p className="access-quiet">{t('access.wherePermanentHint')}</p>
      <p className="access-quiet">{t('access.linksNeedPermanent')}</p>
    </details>}
  </SettingsSection>;
}
