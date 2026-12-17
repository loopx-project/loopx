import './storage-migration';
import { StrictMode, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { App, type AppStart } from './App';
import { loadToken, saveToken } from './api';
import { takeUpdateLocation, type UpdateLocation } from './appHistory';
import { loadHost, saveHost } from './hosts';
import { captureLinkToken } from './link-auth';
import { localeTag } from './i18n';
import 'katex/dist/katex.min.css';
import './styles.css';
import './liquid-glass.css';
import './markdown-html.css';
import './workbench-surface.css';
import './components/goal-surface.css';
import './components/ConversationSkeleton.css';
import './components/goal-home.css';
import './components/goal-team.css';
import './components/artifact-flow.css';
import './components/goal-loop-turn.css';
import './components/image-quote.css';

// The language was settled when the i18n module loaded; the page says so for fonts, screen readers and spell check.
document.documentElement.lang = localeTag();
const update = takeUpdateLocation();

/**
 * Which machine the page shows, and whether it is connected at all. Each machine is a hub of its
 * own, and the demo is a workspace of its own, so switching either starts the app over.
 */
function Root() {
  const [at, setAt] = useState<{ hostId: string | null; start?: AppStart; update?: UpdateLocation }>(() => ({ hostId: loadHost(), update }));
  const [token, setToken] = useState(loadToken);
  // Set when the app starts over on the demo with the connect dialog open, and why.
  const [connect, setConnect] = useState<{ reason?: string } | undefined>();
  useEffect(() => {
    const onHash = () => {
      if (captureLinkToken() !== 'kept') return;
      const next = loadToken();
      if (!next) return;
      setToken(next);
      setConnect(undefined);
      setAt({ hostId: loadHost() });
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  // Without a token there is only the demo, which is no machine.
  const hostId = token ? at.hostId : null;
  return (
    <App
      key={`${token ? 'hub' : 'demo'}:${hostId ?? ''}`}
      token={token}
      hostId={hostId}
      start={at.start}
      update={at.update}
      connect={connect}
      onHost={(hostId, start) => {
        saveHost(hostId);
        setAt({ hostId, start });
      }}
      onToken={(next, reason) => {
        saveToken(next);
        setToken(next);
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
