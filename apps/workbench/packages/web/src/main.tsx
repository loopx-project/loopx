import './storage-migration';
import { StrictMode, useCallback, useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import type { AppStart } from './App';
import { GoalOverviewStartup } from './components/GoalOverviewStartup';
import { goalOverviewStartupScope } from './loopx/startup-read';
import { saveToken } from './api';
import { takeUpdateLocation, type UpdateLocation } from './appHistory';
import { loadHost, saveHost } from './hosts';
import { captureLinkToken, takeInitialLogin } from './link-auth';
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
import './components/GoalEvidenceCard.css';
import './loopx/loopx.css';

// The language was settled when the i18n module loaded; the page says so for fonts, screen readers and spell check.
document.documentElement.lang = localeTag();
const update = takeUpdateLocation();
const initialToken = takeInitialLogin();
const initialOverview = update ? null : goalOverviewStartupScope();
type Application = typeof import('./App');
let workbenchModule: Promise<Application | null> | undefined;
const loadWorkbench = () => workbenchModule ??= import('./App').catch(() => null);
if (!initialOverview) void loadWorkbench();

/**
 * Which machine the page shows, and whether it is connected at all. Each machine is a hub of its
 * own, and the demo is a workspace of its own, so switching either starts the app over.
 */
function Root() {
  const [at, setAt] = useState<{ hostId: string | null; start?: AppStart; update?: UpdateLocation }>(() => ({ hostId: loadHost(), update }));
  const current = useRef(0);
  const [{ token, generation }, setLogin] = useState({ token: initialToken, generation: 0 });
  const [overview, setOverview] = useState(initialOverview);
  const [application, setApplication] = useState<Application | null>();
  const startWorkbench = useCallback(() => { void loadWorkbench().then(setApplication); }, []);
  useEffect(() => {
    if (!overview) {
      startWorkbench();
      return;
    }
    const leaveOverview = () => {
      if (location.hash === overview.route) return;
      setOverview(null);
      startWorkbench();
    };
    window.addEventListener('hashchange', leaveOverview);
    leaveOverview();
    return () => window.removeEventListener('hashchange', leaveOverview);
  }, [overview, startWorkbench]);
  // Set when the app starts over on the demo with the connect dialog open, and why.
  const [connect, setConnect] = useState<{ reason?: string } | undefined>();
  useEffect(() => {
    const onHash = () => {
      const next = captureLinkToken();
      if (!next) return;
      setLogin({ token: next, generation: ++current.current });
      setConnect(undefined);
      setAt({ hostId: loadHost() });
    };
    // The route listener can save the address for a later navigation. Consume
    // the credential first, even when children's effects registered first.
    window.addEventListener('hashchange', onHash, true);
    return () => window.removeEventListener('hashchange', onHash, true);
  }, []);
  // Without a token there is only the demo, which is no machine.
  const hostId = token ? at.hostId : null;
  if (application === null) return <main className="main">
    <p role="alert">{t('app.loadFailed')}</p>
    <button className="ghost" type="button" onClick={() => location.reload()}>{t('common.retry')}</button>
  </main>;
  const App = application?.App;
  const workbench = App && (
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
        saveToken(next, Boolean(reason));
        setLogin({ token: next, generation: ++current.current });
        setConnect(!next && reason ? { reason } : undefined);
        if (next) setAt({ hostId: loadHost() });
      }}
    />
  );
  const scope = overview && token === initialToken && token && !hostId ? { goalId: overview.goalId, token } : null;
  return <GoalOverviewStartup scope={scope} startWorkbench={startWorkbench}>
    {workbench}
  </GoalOverviewStartup>;
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
