import './storage-migration';
import { StrictMode, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { App, type AppStart } from './App';
import { loadToken, saveToken } from './api';
import { takeUpdateLocation, type UpdateLocation } from './appHistory';
import { loadHost, saveHost } from './hosts';
import { captureLinkToken, takeInitialLogin } from './link-auth';
import {
  cardTicketFailureMessageKey,
  captureCardTicketFromLocation,
  exchangeCardTicket,
  nextTokenAfterTicket,
  shouldApplyExchangedToken,
  shouldExchangeCardTicket,
  shouldShowCardTicketLoading,
  type CardTicketExchange,
} from './card-auth';
import { localeTag, t } from './i18n';
import 'katex/dist/katex.min.css';
import './styles.css';
import './liquid-glass.css';
import './markdown-html.css';
import './workbench-surface.css';
import './components/goal-surface.css';
import './components/ConversationSkeleton.css';
import './components/goal-home.css';
import './components/goal-loop-turn.css';
import './components/image-quote.css';

// The language was settled when the i18n module loaded; the page says so for fonts, screen readers and spell check.
document.documentElement.lang = localeTag();
const update = takeUpdateLocation();

/** Scrub the one-time URL credential before anything can copy or retain the address. */
function captureCardTicket(): string {
  return captureCardTicketFromLocation(window.location, rest => {
    history.replaceState(history.state, '', rest || location.pathname);
  });
}

const initialTicket = captureCardTicket();
// Preserve the existing bootstrap/login-link flow: it still owns `?token=wl_…` and bare `#token=…`.
const initialToken = takeInitialLogin();
const initialExchange = initialTicket && shouldExchangeCardTicket(initialToken)
  ? exchangeCardTicket(initialTicket)
  : null;

/**
 * Which machine the page shows, and whether it is connected at all. Each machine is a hub of its
 * own, and the demo is a workspace of its own, so switching either starts the app over.
 */
function Root() {
  const [at, setAt] = useState<{ hostId: string | null; start?: AppStart; update?: UpdateLocation }>(() => ({ hostId: loadHost(), update }));
  const current = useRef(0);
  const ticketRequest = useRef(0);
  const [{ token, generation }, setLogin] = useState({ token: initialToken, generation: 0 });
  const [booting, setBooting] = useState(!!initialExchange);
  // Set when the app starts over on the demo with the connect dialog open, and why.
  const [connect, setConnect] = useState<{ reason?: string } | undefined>();

  useEffect(() => {
    const finishTicket = (result: CardTicketExchange, hadToken: boolean, request: number) => {
      if (request !== ticketRequest.current) return;
      setBooting(false);
      if (!result.ok) {
        // A failed refresh of an existing temporary session leaves that session in place. Only a
        // card that arrived without any login opens Connect with the localized failure.
        if (!hadToken) setConnect({ reason: t(cardTicketFailureMessageKey(result.reason)) });
        return;
      }
      const latest = loadToken();
      const next = nextTokenAfterTicket(latest, result.token);
      // Do not overwrite or remount a permanent/wl_ login completed while the request was in flight.
      if (!shouldApplyExchangedToken(latest, result.token)) return;
      saveToken(next);
      setLogin({ token: next, generation: ++current.current });
      setConnect(undefined);
      setAt({ hostId: loadHost() });
    };

    let initialLive = true;
    if (initialExchange) {
      void initialExchange.then(result => {
        if (initialLive) finishTicket(result, !!initialToken, ticketRequest.current);
      });
    }

    const onHash = () => {
      const ticket = captureCardTicket();
      const nextLink = captureLinkToken();
      if (nextLink) {
        // An explicit wl_ login link always wins over a card ticket in the same navigation.
        ticketRequest.current++;
        setBooting(false);
        setLogin({ token: nextLink, generation: ++current.current });
        setConnect(undefined);
        setAt({ hostId: loadHost() });
        return;
      }
      if (!ticket || !shouldExchangeCardTicket(loadToken())) return;
      const hadToken = !!loadToken();
      const request = ++ticketRequest.current;
      if (shouldShowCardTicketLoading(hadToken)) setBooting(true);
      void exchangeCardTicket(ticket).then(result => finishTicket(result, hadToken, request));
    };
    // The route listener can save the address for a later navigation. Consume
    // the credential first, even when children's effects registered first.
    window.addEventListener('hashchange', onHash, true);
    return () => {
      initialLive = false;
      window.removeEventListener('hashchange', onHash, true);
    };
  }, []);

  if (booting) {
    return <div className="goal-home-loading" role="status" aria-busy="true">{t('common.loading')}</div>;
  }
  // Without a token there is only the demo, which is no machine.
  const hostId = token ? at.hostId : null;
  return (
    <App
      key={`${generation}:${hostId ?? ''}`}
      token={token}
      hostId={hostId}
      start={at.start}
      update={at.update}
      connect={connect}
      onHost={(hostId, start) => {
        if (current.current !== generation) return;
        saveHost(hostId);
        setAt({ hostId, start });
      }}
      onToken={(next, reason) => {
        // A late authorization error from the previous login cannot sign out
        // the new one. Remount on every switch, including link to permanent.
        if (current.current !== generation) return;
        ticketRequest.current++;
        saveToken(next, Boolean(reason));
        setLogin({ token: next, generation: ++current.current });
        setConnect(!next && reason ? { reason } : undefined);
        if (next) setAt({ hostId: loadHost() });
      }}
    />
  );
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
