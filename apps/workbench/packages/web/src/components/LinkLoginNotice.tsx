import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { fetchAuthKind, savedLocalLogin, AuthKindError, type AuthKind } from '../link-auth';

/** What the daemon says this credential is: permanent, or a link with its expiry. A dead link is
 * an error (expired or revoked), so the app can say which — and fall back to the login page. */
export function useAuthKind(token: string | undefined) {
  const [read, setRead] = useState<{ token?: string; auth: AuthKind | null; error: AuthKindError | null; loading: boolean }>(
    { auth: null, error: null, loading: Boolean(token) },
  );
  useEffect(() => {
    if (!token) { setRead({ auth: null, error: null, loading: false }); return; }
    let active = true;
    const controller = new AbortController();
    fetchAuthKind(token, controller.signal)
      .then(auth => { if (active) setRead({ token, auth, error: null, loading: false }); })
      .catch(cause => {
        if (!active || cause instanceof DOMException && cause.name === 'AbortError') return;
        setRead({ token, auth: null, error: cause instanceof AuthKindError ? cause : null, loading: false });
      });
    return () => { active = false; controller.abort(); };
  }, [token]);
  // Do not apply an earlier owner's privileges while a replacement credential is being checked.
  return read.token === token ? { auth: read.auth, error: read.error, loading: read.loading }
    : { auth: null, error: null, loading: Boolean(token) };
}

function expiryDate(expiresAt: string): string {
  const at = Date.parse(expiresAt);
  return Number.isFinite(at) ? new Date(at).toLocaleDateString() : expiresAt;
}

/** Only a click can consult the saved device login. Another tab can sign out
 * or replace it during verification, so check both credentials again at commit. */
export function ResumeLocalLogin({ token, onReplaced, onFailure, className }: {
  token: string;
  onReplaced: (next: string) => void;
  onFailure: () => void;
  className: string;
}) {
  const [waiting, setWaiting] = useState(false);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => {
    setWaiting(false);
    return () => { pending.current?.abort(); pending.current = null; };
  }, [token]);
  const resume = async () => {
    if (pending.current) return;
    const candidate = savedLocalLogin(token);
    if (!candidate) return onFailure();
    const controller = new AbortController();
    pending.current = controller;
    setWaiting(true);
    const timer = setTimeout(() => {
      if (pending.current !== controller) return;
      pending.current = null;
      controller.abort();
      setWaiting(false);
      onFailure();
    }, 15_000);
    const auth = await fetchAuthKind(candidate, controller.signal).catch(() => null);
    clearTimeout(timer);
    if (pending.current !== controller) return;
    pending.current = null;
    setWaiting(false);
    if (controller.signal.aborted || auth?.kind !== 'permanent' || savedLocalLogin(token) !== candidate) {
      return onFailure();
    }
    onReplaced(candidate);
  };
  return <button type="button" className={className} disabled={waiting} onClick={() => void resume()}>
    {waiting ? t('access.verifying') : t('access.resumeLocal')}
  </button>;
}

/**
 * The standing word at the sidebar's foot while the login came through a link: when it runs out,
 * and where the permanent token goes. A day or less turns it warning-coloured — still quiet, just
 * no longer possible to miss. Clicking opens Settings > Access.
 */
export function LinkLoginNotice({ auth, onOpenAccess, localToken, onReplaced }: {
  auth: AuthKind; onOpenAccess: () => void; localToken?: string; onReplaced: (next: string) => void;
}) {
  if (auth.kind !== 'link') return null;
  if (localToken && savedLocalLogin(localToken)) {
    return <ResumeLocalLogin token={localToken} className="link-login-notice"
      onReplaced={onReplaced} onFailure={onOpenAccess} />;
  }
  const msLeft = Date.parse(auth.expiresAt) - Date.now();
  const soon = Number.isFinite(msLeft) && msLeft <= 24 * 60 * 60 * 1000;
  return <button type="button" className={`link-login-notice${soon ? ' soon' : ''}`} onClick={onOpenAccess}>
    <span className="link-login-notice-text">
      {soon ? t('auth.linkNoticeSoon', expiryDate(auth.expiresAt)) : t('auth.linkNotice', expiryDate(auth.expiresAt))}
    </span>
  </button>;
}
