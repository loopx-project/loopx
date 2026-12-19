// Runs before the first paint so saved appearance is applied without flash and login links scrub
// their token from the address bar before React mounts. Served as an external same-origin script
// so the SPA Content-Security-Policy can enforce `script-src 'self'` without `'unsafe-inline'`.
try {
  var saved = JSON.parse(localStorage.getItem('calli.appearance') || '{}');
  var dark = saved.mode === 'dark' || (saved.mode !== 'light' && matchMedia('(prefers-color-scheme: dark)').matches);
  document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
  // A saved palette is honoured as-is; nothing saved opens on the default, which is spelled
  // here because this runs before the bundle (it must match DEFAULT_APPEARANCE.palette).
  if (typeof saved.palette === 'string') document.documentElement.setAttribute('data-palette', saved.palette);
  else document.documentElement.setAttribute('data-palette', 'codex');
} catch (e) {}

// A login link carries its token in the query, in the fragment's own query (this app routes
// by hash), or bare in the fragment (which never reaches a server). Scrub it immediately.
// Pass the initial login to the same policy that handles a link opened while the app runs.
try {
  (function () {
    var u = new URL(location.href);
    var token = u.searchParams.get('token') || '';
    u.searchParams.delete('token');
    var rawHash = u.hash.charAt(0) === '#' ? u.hash.slice(1) : u.hash;
    var at = rawHash.indexOf('?');
    var route = at === -1 ? rawHash : rawHash.slice(0, at);
    var bare = at === -1 && route.indexOf('token=') === 0;
    var params = new URLSearchParams(bare ? rawHash : at === -1 ? '' : rawHash.slice(at + 1));
    if (params.has('token')) { token = token || params.get('token') || ''; params.delete('token'); }
    var kept = bare ? params.toString() : route + (params.toString() ? '?' + params.toString() : '');
    if (!token.trim()) return;
    var rest = u.pathname + u.search + (kept ? '#' + kept : '');
    history.replaceState(null, '', rest || location.pathname);
    Object.defineProperty(window, 'takeWorkbenchLogin', {
      configurable: true,
      value: function () {
        delete window.takeWorkbenchLogin;
        return token.trim();
      },
    });
  })();
} catch (e) {}

// loopx-goal-startup:start
// A local Goal bookmark already identifies both reads needed before its evidence
// can render. Start them while the app loads and let the normal readers take over.
try {
  (function () {
    var route = location.hash;
    var match = /^#\/goals\/([^/?]+)\/overview$/.exec(route);
    if (!match || localStorage.getItem('calli.host')) return;
    var token = localStorage.getItem('calli.token');
    if (!token) return;
    var goalId = decodeURIComponent(match[1]);
    if (!/^[a-z0-9][a-z0-9_.:-]{0,127}$/i.test(goalId)) return;
    var pending = new Map();
    var timer = setTimeout(cancel, 1500);
    window.addEventListener('hashchange', cancel);
    window.addEventListener('pagehide', cancel);
    function detach() {
      delete window.takeLoopxStartupRead;
      delete window.getLoopxGoalStartup;
      clearTimeout(timer);
      window.removeEventListener('hashchange', cancel);
      window.removeEventListener('pagehide', cancel);
    }
    function cancel() {
      for (var entry of pending.values()) entry.controller.abort();
      pending.clear();
      detach();
    }
    function prime(path) {
      var controller = new AbortController();
      var response = fetch(path, { signal: controller.signal, headers: { Authorization: 'Bearer ' + token } })
        .catch(function () { return null; });
      pending.set(path, { controller: controller, response: response });
    }
    var query = new URLSearchParams({ goal_id: goalId, view: 'recent-evidence' });
    prime('/api/loopx/status.json');
    prime('/api/loopx/api/chat/explore-results?' + query);
    window.getLoopxGoalStartup = function () {
      if (location.hash !== route || localStorage.getItem('calli.host') || localStorage.getItem('calli.token') !== token) return null;
      return { goalId: goalId, route: route };
    };
    window.takeLoopxStartupRead = async function (path, auth, signal) {
      if (auth !== token || location.hash !== route || (signal && signal.aborted)) return null;
      var entry = pending.get(path);
      if (!entry) return null;
      var response = await entry.response;
      if (pending.get(path) !== entry || location.hash !== route || (signal && signal.aborted)) return null;
      pending.delete(path);
      if (!pending.size) detach();
      return response && response.ok ? response : null;
    };
  })();
} catch (e) {}
// loopx-goal-startup:end
