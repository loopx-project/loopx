// Offline regression tests for scripts/update-node.sh against the LoopX monorepo layout
// (root package.json without "build", application under apps/workbench/).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const workbenchRoot = join(dirname(fileURLToPath(import.meta.url)), '../../..');
const updateScript = join(workbenchRoot, 'scripts/update-node.sh');
const realNpm = spawnSync('sh', ['-c', 'command -v npm'], { encoding: 'utf8' }).stdout.trim();

function git(cwd, ...args) {
  const res = spawnSync('git', args, { cwd, encoding: 'utf8' });
  assert.equal(res.status, 0, res.stderr || res.stdout);
  return res.stdout.trim();
}

// The replacement started, but its health was never confirmed.
const failedSwitch = `#!/usr/bin/env sh
cd "$(dirname "$0")/.." || exit 1
pwd -P > "$LOOPX_WORKBENCH_TEST_STATE/running-cwd"
exit 1
`;

function makeFixture(t) {
  const root = mkdtempSync(join(tmpdir(), 'loopx-workbench-update-node-'));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const home = join(root, 'home');
  const bin = join(root, 'bin');
  const state = join(root, 'state');
  const upstream = join(root, 'upstream');
  for (const dir of [home, bin, state, join(upstream, 'apps/workbench/scripts'), join(upstream, 'unrelated')]) {
    mkdirSync(dir, { recursive: true });
  }

  // Root monorepo package.json deliberately has no "build" script, matching LoopX root.
  writeFileSync(join(upstream, 'package.json'), JSON.stringify({ name: 'loopx-monorepo-root', private: true }, null, 2));
  writeFileSync(join(upstream, 'unrelated/readme.txt'), 'not workbench\n');
  writeFileSync(
    join(upstream, 'apps/workbench/package.json'),
    JSON.stringify({
      name: '@loopx/workbench',
      private: true,
      scripts: {
        start: 'node start.mjs',
        build: 'node -e "require(\'fs\').mkdirSync(\'dist\', { recursive: true }); require(\'fs\').writeFileSync(\'dist/built.txt\', \'ok\')"',
      },
    }, null, 2),
  );
  writeFileSync(join(upstream, 'apps/workbench/start.mjs'), "console.log('fixture service started');\n");
  const restartScript = '#!/usr/bin/env sh\necho "restart $*" >> "$LOOPX_WORKBENCH_TEST_STATE/restart.log"\n[ ! -e "$LOOPX_WORKBENCH_TEST_STATE/restart-fails" ] || exit 1\ncd "$(dirname "$0")/.." && npm start --silent\n';
  writeFileSync(join(upstream, 'apps/workbench/scripts/restart.sh'), restartScript);
  chmodSync(join(upstream, 'apps/workbench/scripts/restart.sh'), 0o755);

  git(upstream, 'init', '-q', '-b', 'main');
  git(upstream, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '.');
  git(upstream, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'v1');

  // Stand-in tools: systemctl tracks unit + drop-ins; curl returns idle threads + healthy server;
  // npm skips network install while delegating `npm run build` to the real npm binary.
  const systemctlShim = `#!/usr/bin/env bash
set -euo pipefail
UNIT="$HOME/.config/systemd/user/loopx-workbench.service"
DROP_DIR="$HOME/.config/systemd/user/loopx-workbench.service.d"
echo "$*" >> "$LOOPX_WORKBENCH_TEST_STATE/systemctl.log"
if [[ " $* " == *" restart loopx-workbench "* ]]; then
  [[ ! -f "$LOOPX_WORKBENCH_TEST_STATE/restart-fails" ]] || exit 1
  cd "$(systemctl --user show -p WorkingDirectory --value loopx-workbench)"
  pwd -P > "$LOOPX_WORKBENCH_TEST_STATE/running-cwd"
  exec npm start --silent
fi
if [[ " $* " == *" start loopx-workbench "* ]]; then
  [[ ! -f "$LOOPX_WORKBENCH_TEST_STATE/start-fails" ]] || exit 1
  rm -f "$LOOPX_WORKBENCH_TEST_STATE/no-pid"
  exit 0
fi
if [[ " $* " == *" show -p FragmentPath "* ]]; then
  [[ -f "$UNIT" ]] && echo "$UNIT"
  exit 0
fi
if [[ " $* " == *" show -p MainPID "* ]]; then
  if [[ -e "$LOOPX_WORKBENCH_TEST_STATE/no-pid" ]]; then echo 0; else echo 4242; fi
  exit 0
fi
if [[ " $* " == *" show -p WorkingDirectory "* ]]; then
  pin=""
  if [[ -d "$DROP_DIR" ]]; then
    for f in $(ls "$DROP_DIR"/*.conf 2>/dev/null | sort); do
      val=$(sed -n 's/^WorkingDirectory=//p' "$f" | tail -n 1)
      [[ -n "$val" ]] && pin="$val"
    done
  fi
  if [[ -n "$pin" ]]; then echo "$pin"; elif [[ -f "$UNIT" ]]; then sed -n 's/^WorkingDirectory=//p' "$UNIT"; fi
  exit 0
fi
exit 0
`;
  const readlinkShim = `#!/usr/bin/env sh
if [ "$1" != "/proc/4242/cwd" ]; then exec /usr/bin/readlink "$@"; fi
if [ -f "$LOOPX_WORKBENCH_TEST_STATE/running-cwd" ]; then
  cat "$LOOPX_WORKBENCH_TEST_STATE/running-cwd"
else
  systemctl --user show -p WorkingDirectory --value loopx-workbench
fi
`;
  const curlShim = `#!/usr/bin/env sh
after=0
for flag in "$@"; do
  if [ "$after" = 1 ]; then printf '%s\\n' "$flag" >> "$LOOPX_WORKBENCH_TEST_STATE/sockets"; break; fi
  [ "$flag" != "--unix-socket" ] || after=1
done
case "$*" in
  *"/api/threads?archived=1"*)
    if [ -e "$LOOPX_WORKBENCH_TEST_STATE/running-cwd" ] && [ -e "$LOOPX_WORKBENCH_TEST_STATE/archive-refused" ]; then
      echo refused >> "$LOOPX_WORKBENCH_TEST_STATE/observed"
      exit 7
    fi
    printf '[]200' ;;
  */api/threads*)
    if [ -e "$LOOPX_WORKBENCH_TEST_STATE/running-cwd" ] && [ -e "$LOOPX_WORKBENCH_TEST_STATE/archive-refused" ]; then
      echo running >> "$LOOPX_WORKBENCH_TEST_STATE/observed"
      printf '[{"status":"running"}]200'
      exit 0
    fi
    checks="$LOOPX_WORKBENCH_TEST_STATE/checks"
    if [ -s "$checks" ]; then
      head -n 1 "$checks" | tr -d '\\n'
      sed '1d' "$checks" > "$checks.tmp" && mv "$checks.tmp" "$checks"
      exit 0
    fi
    if [ -f "$LOOPX_WORKBENCH_TEST_STATE/reject-check" ]; then
      rm "$LOOPX_WORKBENCH_TEST_STATE/reject-check"
      printf '403'
      exit 22
    fi
    if [ -f "$LOOPX_WORKBENCH_TEST_STATE/pending-handoff" ]; then
      rm "$LOOPX_WORKBENCH_TEST_STATE/pending-handoff"
      printf '[{"status":"idle","loopx":{"handoffInProgress":true}}]'
    else
      printf '[]'
    fi
    case "$*" in *http_code*) printf '200' ;; esac ;;
  */api/health*)
    echo check >> "$LOOPX_WORKBENCH_TEST_STATE/health.log"
    [ ! -e "$LOOPX_WORKBENCH_TEST_STATE/unhealthy" ] ;;
  *) exit 1 ;;
esac
`;
  const npmShim = `#!/usr/bin/env sh
echo "$*" >> "$LOOPX_WORKBENCH_TEST_STATE/npm.log"
if [ "$1" = "install" ]; then exit 0; fi
exec "${realNpm}" "$@"
`;
  for (const [name, body] of [['systemctl', systemctlShim], ['readlink', readlinkShim], ['curl', curlShim], ['npm', npmShim], ['sleep', '#!/usr/bin/env sh\nexit 0\n']]) {
    const file = join(bin, name);
    writeFileSync(file, body);
    chmodSync(file, 0o755);
  }

  const clone = join(home, 'code/loopx');
  git(root, 'clone', '-q', upstream, clone);
  const unitDir = join(home, '.config/systemd/user');
  mkdirSync(unitDir, { recursive: true });
  writeFileSync(join(unitDir, 'loopx-workbench.service'), `[Service]\nWorkingDirectory=${join(clone, 'apps/workbench')}\n`);

  const advanceUpstream = (label) => {
    writeFileSync(join(upstream, 'apps/workbench/revision.txt'), label);
    git(upstream, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '.');
    git(upstream, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', label);
    return git(upstream, 'rev-parse', '--short', 'HEAD');
  };

  const runUpdater = (repoArg, dry = '0', socket = join(home, 'daemon.sock'), nodeSocket = '') =>
    spawnSync('sh', [updateScript, 'loopx-workbench', socket, repoArg, dry, '0'], {
      env: { ...process.env, HOME: home, PATH: `${bin}:${process.env.PATH}`, LOOPX_WORKBENCH_TEST_STATE: state, LOOPX_WORKBENCH_SOCKET: nodeSocket },
      encoding: 'utf8',
    });

  return { root, home, state, upstream, clone, advanceUpstream, runUpdater };
}

// Fetch metadata may change; the installed checkout, including untracked runtime files, may not.
function checkoutBytes(root) {
  return Object.fromEntries(readdirSync(root, { withFileTypes: true }).filter(entry => entry.name !== '.git')
    .flatMap(entry => entry.isDirectory()
      ? Object.entries(checkoutBytes(join(root, entry.name))).map(([path, bytes]) => [`${entry.name}/${path}`, bytes])
      : [[entry.name, readFileSync(join(root, entry.name)).toString('base64')]]));
}

for (const mode of ['branch', 'installed-detached', 'detached']) {
  test(`first update with a failed build preserves the live checkout and can restart it (${mode})`, t => {
    const { home, state, upstream, clone, advanceUpstream, runUpdater } = makeFixture(t);
    if (mode !== 'branch') git(clone, 'checkout', '--detach', '-q', 'HEAD');
    if (mode === 'installed-detached') {
      git(clone, 'sparse-checkout', 'set', 'apps/workbench');
      writeFileSync(join(clone, '.git/loopx-workbench-installed-revision'), `${git(clone, 'rev-parse', 'HEAD')}\n`);
    }
    const oldWorkdir = join(clone, 'apps/workbench');
    writeFileSync(join(oldWorkdir, 'runtime-local.txt'), 'keep the installed runtime bytes\n');
    const marker = join(clone, '.git/loopx-workbench-installed-revision');
    const before = {
      head: git(clone, 'rev-parse', 'HEAD'),
      marker: existsSync(marker) ? readFileSync(marker, 'utf8') : null,
      bytes: checkoutBytes(clone),
    };
    // The candidate cannot start without a successful build. A checkout/merge in place
    // would destroy the old service's npm start even though the candidate never passed.
    writeFileSync(join(upstream, 'apps/workbench/package.json'), JSON.stringify({
      name: '@loopx/workbench', private: true, scripts: { build: 'exit 1' },
    }));
    const candidate = advanceUpstream('first-update-broken');
    const failed = runUpdater(clone);
    assert.equal(failed.status, 0, failed.stdout + failed.stderr);
    assert.match(failed.stdout, /^fail build failed; the running daemon was left alone$/m);
    assert.equal(existsSync(join(home, `.local/share/loopx-workbench-${candidate}`)), false);
    assert.equal(existsSync(join(home, '.config/systemd/user/loopx-workbench.service.d')), false, 'no service switch before a successful build');
    assert.equal(existsSync(join(state, 'restart.log')), false, 'the updater did not restart the active service');
    const restarted = spawnSync(join(oldWorkdir, 'scripts/restart.sh'), ['--no-build'], {
      env: { ...process.env, HOME: home, LOOPX_WORKBENCH_TEST_STATE: state }, encoding: 'utf8',
    });
    assert.deepEqual({
      head: git(clone, 'rev-parse', 'HEAD'),
      marker: existsSync(marker) ? readFileSync(marker, 'utf8') : null,
      bytes: checkoutBytes(clone), restartStatus: restarted.status,
    }, { ...before, restartStatus: 0 }, restarted.stderr);
    assert.match(restarted.stdout, /fixture service started/);
  });
}

test('update-node builds apps/workbench when given either monorepo root or apps/workbench subdirectory', (t) => {
  const { home, state, clone, advanceUpstream, runUpdater } = makeFixture(t);

  // --check selects the fetched revision without advancing the service's original checkout.
  const originalHead = git(clone, 'rev-parse', 'HEAD');
  writeFileSync(join(clone, 'apps/workbench/runtime-local.txt'), 'not release source');
  const rev2 = advanceUpstream('v2');
  const check = runUpdater(clone, '1');
  assert.match(check.stdout, new RegExp(`would update: .* -> loopx-workbench-${rev2}`));
  assert.equal(git(clone, 'rev-parse', 'HEAD'), originalHead);

  const res2 = runUpdater(clone, '0');
  assert.equal(res2.status, 0, res2.stdout + res2.stderr);
  assert.match(res2.stdout, new RegExp(`done: the service runs loopx-workbench-${rev2}`));
  const snap2 = join(home, `.local/share/loopx-workbench-${rev2}`);
  assert.equal(readFileSync(join(snap2, 'dist/built.txt'), 'utf8'), 'ok');
  assert.equal(readFileSync(join(snap2, 'revision.txt'), 'utf8'), 'v2', 'build the fetched tree, not the original checkout');
  assert.equal(existsSync(join(snap2, 'runtime-local.txt')), false, 'untracked runtime data does not enter a release');
  assert.equal(git(clone, 'rev-parse', 'HEAD'), originalHead, 'the old startup directory remains restartable after switching too');
  assert.equal(existsSync(join(snap2, 'unrelated')), false, 'snapshot contains workbench app root, not monorepo extras');
  const pinPath = join(home, '.config/systemd/user/loopx-workbench.service.d/90-loopx-workbench-release.conf');
  assert.match(readFileSync(pinPath, 'utf8'), new RegExp(`^WorkingDirectory=${snap2}$`, 'm'));
  assert.match(readFileSync(join(state, 'restart.log'), 'utf8'), /restart --no-build/);

  // Re-running on an already-switched snapshot reports current without rebuilding.
  const same = runUpdater(clone, '0');
  assert.equal(same.status, 0);
  assert.match(same.stdout, new RegExp(`^current: the service already runs loopx-workbench-${rev2}$`, 'm'));

  // Advance again and pass <clone>/apps/workbench directly.
  const rev3 = advanceUpstream('v3');
  const res3 = runUpdater(join(clone, 'apps/workbench'), '0');
  assert.equal(res3.status, 0, res3.stdout + res3.stderr);
  assert.match(res3.stdout, new RegExp(`done: the service runs loopx-workbench-${rev3}`));
  assert.match(readFileSync(pinPath, 'utf8'), new RegExp(`^WorkingDirectory=${join(home, `.local/share/loopx-workbench-${rev3}`)}$`, 'm'));

  // Unrelated subdirectories inside the monorepo still fail closed.
  const bad = runUpdater(join(clone, 'unrelated'), '0');
  assert.match(bad.stdout, /^fail no clone at /m);
});

test('build and restart use the shared control plane from the same fetched commit', t => {
  const { home, upstream, clone, state, advanceUpstream, runUpdater } = makeFixture(t);
  const source = join(upstream, 'loopx/control_plane');
  mkdirSync(source, { recursive: true });
  writeFileSync(join(source, 'contract.mjs'), "export const value = 'matching release';\n");
  const app = join(upstream, 'apps/workbench');
  writeFileSync(join(app, 'build.mjs'), [
    "import { value } from '../../loopx/control_plane/contract.mjs';",
    "import { writeFileSync } from 'node:fs';",
    "writeFileSync('built.txt', value);",
  ].join('\n'));
  writeFileSync(join(app, 'package.json'), JSON.stringify({
    private: true, scripts: { build: 'node build.mjs', start: 'node start.mjs' },
  }));
  const revision = advanceUpstream('requires-shared-source');
  const bundle = join(home, `.local/share/loopx-workbench-${revision}`);
  const result = runUpdater(clone);
  assert.match(result.stdout, /^done:/m, result.stdout + result.stderr);
  assert.equal(readFileSync(join(bundle, 'apps/workbench/built.txt'), 'utf8'), 'matching release');
  assert.equal(existsSync(join(bundle, 'unrelated')), false);
  assert.equal(existsSync(join(clone, 'loopx')), false);
  assert.match(runUpdater(clone).stdout, /^current:/m);
  assert.equal(readFileSync(join(state, 'restart.log'), 'utf8').trim(), 'restart --no-build');
});

test('a failed rollback reports the outage without claiming the old service is healthy', t => {
  const { clone, state, upstream, runUpdater, advanceUpstream } = makeFixture(t);
  writeFileSync(join(upstream, 'apps/workbench/scripts/restart.sh'), failedSwitch);
  advanceUpstream('cannot-start');
  writeFileSync(join(state, 'restart-fails'), '');
  const result = runUpdater(clone);
  assert.match(result.stdout, /^fail .*rollback failed/m);
  assert.doesNotMatch(result.stdout, /back on |rolled back/);
});

test('switches preserve other service settings and an existing snapshot', t => {
  const { home, clone, runUpdater, advanceUpstream } = makeFixture(t);
  const directory = join(home, '.config/systemd/user/loopx-workbench.service.d');
  mkdirSync(directory);
  const pin = join(directory, '95-local.conf');
  const oldPath = join(clone, 'apps/workbench');
  const original = `[Service]\nEnvironment=LANG=C\nWorkingDirectory=${oldPath}\nRestart=always\n`;
  writeFileSync(pin, original);
  const revision = advanceUpstream('another-snapshot-exists');
  const occupied = join(home, '.local/share/loopx-workbench-' + revision);
  mkdirSync(occupied, { recursive: true });
  writeFileSync(join(occupied, 'previous.txt'), 'keep this snapshot');
  const result = runUpdater(clone);
  assert.match(result.stdout, /^done:/m, result.stdout + result.stderr);
  const content = readFileSync(pin, 'utf8');
  const target = /^WorkingDirectory=(.+)$/m.exec(content)[1];
  assert.ok(target.startsWith(occupied + '.'));
  assert.equal(content, original.replace(oldPath, target));
  assert.deepEqual(readdirSync(occupied), ['previous.txt']);
  assert.match(runUpdater(clone).stdout, /^current:/m);
});

test('health failure on both versions cannot report a successful rollback', t => {
  const { state, home, clone, runUpdater, advanceUpstream } = makeFixture(t);
  const directory = join(home, '.config/systemd/user/loopx-workbench.service.d');
  mkdirSync(directory);
  const pin = join(directory, '95-local.conf');
  const original = `[Service]\nWorkingDirectory=${join(clone, 'apps/workbench')}\nRestart=always\n`;
  writeFileSync(pin, original);
  writeFileSync(join(state, 'unhealthy'), '');
  advanceUpstream('unhealthy');
  const result = runUpdater(clone);
  assert.match(result.stdout, /^fail .*rollback failed/m);
  assert.doesNotMatch(result.stdout, /back on |rolled back/);
  assert.equal(readFileSync(pin, 'utf8'), original);
  assert.equal(readFileSync(join(state, 'health.log'), 'utf8').trim().split('\n').length, 60);
});

test('update-node leaves the active service untouched when build fails and supports detached install.sh clones', (t) => {
  const { home, upstream, advanceUpstream, runUpdater } = makeFixture(t);

  // Simulate an install.sh sparse detached checkout at ~/.local/share/loopx-workbench with default empty repo arg.
  const sparseClone = join(home, '.local/share/loopx-workbench');
  mkdirSync(dirname(sparseClone), { recursive: true });
  git(home, 'clone', '--filter=blob:none', '--depth', '1', '--no-checkout', `file://${upstream}`, sparseClone);
  git(sparseClone, 'sparse-checkout', 'set', 'apps/workbench');
  git(sparseClone, 'fetch', '--depth', '1', 'origin', 'main');
  git(sparseClone, 'checkout', '--detach', '-q', 'FETCH_HEAD');
  writeFileSync(join(sparseClone, '.git/loopx-workbench-installed-revision'), `${git(sparseClone, 'rev-parse', 'HEAD')}\n`);
  const installed = readFileSync(join(sparseClone, '.git/loopx-workbench-installed-revision'), 'utf8');
  writeFileSync(join(home, '.config/systemd/user/loopx-workbench.service'), `[Service]\nWorkingDirectory=${join(sparseClone, 'apps/workbench')}\n`);

  const rev2 = advanceUpstream('v2-sparse');
  const ok = runUpdater('', '0');
  assert.equal(ok.status, 0, ok.stdout + ok.stderr);
  assert.match(ok.stdout, new RegExp(`done: the service runs loopx-workbench-${rev2}`));
  assert.equal(git(sparseClone, 'rev-parse', 'HEAD'), installed.trim());
  assert.equal(readFileSync(join(sparseClone, '.git/loopx-workbench-installed-revision'), 'utf8'), installed);
  assert.equal(readFileSync(join(home, `.local/share/loopx-workbench-${rev2}/revision.txt`), 'utf8'), 'v2-sparse');

  // Break the workbench build on upstream and verify active WorkingDirectory stays on rev2.
  writeFileSync(
    join(upstream, 'apps/workbench/package.json'),
    JSON.stringify({ name: '@loopx/workbench', private: true, scripts: { build: 'exit 1' } }, null, 2),
  );
  git(upstream, '-c', 'user.name=t', '-c', 'user.email=t@t', 'add', '.');
  git(upstream, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'broken-build');
  const revBroken = git(upstream, 'rev-parse', '--short', 'HEAD');

  const failed = runUpdater('', '0');
  assert.match(failed.stdout, /^fail build failed; the running daemon was left alone$/m);
  assert.equal(existsSync(join(home, `.local/share/loopx-workbench-${revBroken}`)), false);
  const pinPath = join(home, '.config/systemd/user/loopx-workbench.service.d/90-loopx-workbench-release.conf');
  assert.match(readFileSync(pinPath, 'utf8'), new RegExp(`^WorkingDirectory=${join(home, `.local/share/loopx-workbench-${rev2}`)}$`, 'm'));
});

test('a failed first service switch can restart the untouched original checkout', t => {
  const { home, state, upstream, clone, advanceUpstream, runUpdater } = makeFixture(t);
  const oldWorkdir = join(clone, 'apps/workbench');
  const head = git(clone, 'rev-parse', 'HEAD'), bytes = checkoutBytes(clone);
  writeFileSync(join(upstream, 'apps/workbench/scripts/restart.sh'), failedSwitch);
  advanceUpstream('cannot-start-candidate');
  const failed = runUpdater(clone);
  assert.equal(failed.status, 0, failed.stderr);
  assert.match(failed.stdout, /^fail the switch failed; back on workbench$/m);
  assert.match(failed.stdout, /fixture service started/, 'rollback executed the original npm start');
  assert.equal(readFileSync(join(state, 'health.log'), 'utf8').trim(), 'check');
  assert.equal(git(clone, 'rev-parse', 'HEAD'), head);
  assert.deepEqual(checkoutBytes(clone), bytes);
  assert.match(readFileSync(join(home, '.config/systemd/user/loopx-workbench.service.d/90-loopx-workbench-release.conf'), 'utf8'),
    new RegExp(`^WorkingDirectory=${oldWorkdir}$`, 'm'));
  assert.equal(existsSync(join(state, 'restart.log')), false, 'never execute the legacy restart helper');
  assert.match(readFileSync(join(state, 'systemctl.log'), 'utf8'), /^--user restart loopx-workbench$/m);
});

test('a partial idle check on a live replacement never restarts it during rollback', t => {
  const { home, state, upstream, clone, advanceUpstream, runUpdater } = makeFixture(t);
  writeFileSync(join(upstream, 'apps/workbench/scripts/restart.sh'), failedSwitch);
  writeFileSync(join(state, 'archive-refused'), '');
  const next = advanceUpstream('incomplete-replacement-activity');
  const result = runUpdater(clone);
  assert.match(result.stdout, /^fail .*rollback failed/m, result.stdout);
  assert.doesNotMatch(result.stdout, /back on |rolled back/);
  assert.equal(readFileSync(join(state, 'observed'), 'utf8'), 'running\nrefused\n');
  assert.equal(existsSync(join(state, 'restart.log')), false);
  assert.doesNotMatch(readFileSync(join(state, 'systemctl.log'), 'utf8'), /--user (re)?start /);
  assert.equal(
    realpathSync(readFileSync(join(state, 'running-cwd'), 'utf8').trim()),
    realpathSync(join(home, '.local/share/loopx-workbench-' + next)),
  );
});

test('branch selection preserves local-ahead releases and refuses divergent upstream without merging', t => {
  const { home, clone, advanceUpstream, runUpdater } = makeFixture(t);
  writeFileSync(join(clone, 'apps/workbench/local.txt'), 'local-ahead revision');
  git(clone, 'add', 'apps/workbench/local.txt');
  git(clone, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'local-ahead');
  const head = git(clone, 'rev-parse', 'HEAD'), short = git(clone, 'rev-parse', '--short', 'HEAD');
  const ok = runUpdater(clone);
  assert.match(ok.stdout, new RegExp(`done: the service runs loopx-workbench-${short}`));
  assert.equal(readFileSync(join(home, `.local/share/loopx-workbench-${short}/local.txt`), 'utf8'), 'local-ahead revision');
  const divergent = advanceUpstream('upstream-diverged');
  const refused = runUpdater(clone);
  assert.match(refused.stdout, /^fail the clone has moved away from origin\/main; it needs a person$/m);
  assert.equal(git(clone, 'rev-parse', 'HEAD'), head);
  assert.equal(existsSync(join(home, `.local/share/loopx-workbench-${divergent}`)), false);
});

test('an unchanged live process cannot acknowledge a switch even when the socket stays healthy', t => {
  const { clone, state, advanceUpstream, runUpdater } = makeFixture(t);
  advanceUpstream('candidate');
  writeFileSync(join(state, 'running-cwd'), join(clone, 'apps/workbench') + '\n');
  const result = runUpdater(clone);
  assert.match(result.stdout, /^fail .*rolled back/m, result.stdout);
  assert.doesNotMatch(result.stdout, /^done:|^current:/m);
  assert.equal(readFileSync(join(state, 'restart.log'), 'utf8').trim(), 'restart --no-build');
  assert.doesNotMatch(readFileSync(join(state, 'systemctl.log'), 'utf8'), /--user (re)?start /);
});

test('a release marker alone cannot serve as a current or healthy process readback', t => {
  const { clone, state, advanceUpstream, runUpdater } = makeFixture(t);
  advanceUpstream('new-build');
  assert.match(runUpdater(clone).stdout, /^done:/m);
  writeFileSync(join(state, 'running-cwd'), join(clone, 'apps/workbench') + '\n');
  assert.match(runUpdater(clone).stdout, /^fail .*running/m);
  rmSync(join(state, 'running-cwd'));
  writeFileSync(join(state, 'no-pid'), '');
  assert.match(runUpdater(clone).stdout, /^fail /m);
  rmSync(join(state, 'no-pid'));
  writeFileSync(join(state, 'unhealthy'), '');
  assert.match(runUpdater(clone).stdout, /^fail /m);
  assert.equal(readFileSync(join(state, 'restart.log'), 'utf8').trim(), 'restart --no-build');
});

test('a rejected node idle check does not wait forever or change the service', t => {
  const { clone, home, state, runUpdater, advanceUpstream } = makeFixture(t);
  advanceUpstream('idle-check-denied');
  writeFileSync(join(state, 'reject-check'), '');
  const result = runUpdater(clone);
  assert.match(result.stdout, /^fail .*idle check/m, result.stdout);
  assert.equal(existsSync(join(state, 'restart.log')), false);
  assert.equal(existsSync(join(home, '.config/systemd/user/loopx-workbench.service.d')), false);
});

test('an idle node with an active handoff is waited on before the switch', t => {
  const { clone, state, runUpdater, advanceUpstream } = makeFixture(t);
  advanceUpstream('wait-for-handoff');
  writeFileSync(join(state, 'pending-handoff'), '');
  const result = runUpdater(clone);
  assert.match(result.stdout, /waiting for 1 running thread/);
  assert.match(result.stdout, /^done:/m);
});

test('node update uses the configured socket for both idle and health and respects an explicit override', t => {
  const { home, clone, state, advanceUpstream, runUpdater } = makeFixture(t);
  const nodeSocket = join(home, 'custom node.sock');
  const sockets = join(state, 'sockets');
  advanceUpstream('custom-socket');
  const updated = runUpdater(clone, '0', '', nodeSocket);
  assert.match(updated.stdout, /^done:/m, updated.stdout);
  assert.deepEqual([...new Set(readFileSync(sockets, 'utf8').trimEnd().split('\n'))], [nodeSocket]);
  writeFileSync(sockets, '');
  const explicit = join(home, 'explicit.sock');
  assert.match(runUpdater(clone, '0', explicit, nodeSocket).stdout, /^current:/m);
  assert.equal(readFileSync(sockets, 'utf8'), explicit + '\n');
  mkdirSync(join(home, '.local/state/loochat'), { recursive: true });
  writeFileSync(sockets, '');
  assert.match(runUpdater(clone, '0', '').stdout, /^current:/m);
  assert.equal(readFileSync(sockets, 'utf8'), join(home, '.local/state/loochat/daemon.sock') + '\n');
  for (const ambiguous of ['off', 'relative.sock']) {
    assert.match(runUpdater(clone, '0', '', ambiguous).stdout, /^fail .*absolute LOOPX_WORKBENCH_SOCKET/m);
  }
});

test('three consecutive unreadable idle checks leave the running service untouched', t => {
  const { home, clone, state, advanceUpstream, runUpdater } = makeFixture(t);
  advanceUpstream('cannot-observe-idle');
  writeFileSync(join(state, 'checks'), '000\nnot-json200\n[{}]200\n[]200\n');
  const result = runUpdater(clone);
  assert.match(result.stdout, /^fail .*idle check.*socket/m, result.stdout);
  assert.equal(readFileSync(join(state, 'checks'), 'utf8'), '[]200\n');
  assert.equal(existsSync(join(state, 'restart.log')), false);
  assert.equal(existsSync(join(home, '.config/systemd/user/loopx-workbench.service.d')), false);
});

test('legitimate busy replies reset the idle check error limit and keep waiting', t => {
  const { clone, state, advanceUpstream, runUpdater } = makeFixture(t);
  advanceUpstream('brief-outage');
  const busy = '[{"status":"running"}]200\n';
  writeFileSync(join(state, 'checks'), '000\n503\n' + busy.repeat(4) + '000\n000\n[]200\n');
  const result = runUpdater(clone);
  assert.match(result.stdout, /waiting for 1 running thread/);
  assert.match(result.stdout, /^done:/m, result.stdout);
  assert.equal(readFileSync(join(state, 'checks'), 'utf8'), '');
});

test('a rejected restart restores the pin without restarting the verified live checkout', t => {
  const { home, state, upstream, clone, advanceUpstream, runUpdater } = makeFixture(t);
  const original = join(clone, 'apps/workbench');
  writeFileSync(join(state, 'running-cwd'), original + '\n');
  writeFileSync(join(upstream, 'apps/workbench/scripts/restart.sh'), '#!/usr/bin/env sh\nexit 1\n');
  advanceUpstream('cannot-read-candidate-activity');
  const result = runUpdater(clone);
  assert.match(result.stdout, /^fail the switch failed; back on workbench$/m);
  assert.equal(existsSync(join(state, 'restart.log')), false);
  assert.equal(readFileSync(join(state, 'health.log'), 'utf8').trim(), 'check');
  const pin = join(home, '.config/systemd/user/loopx-workbench.service.d/90-loopx-workbench-release.conf');
  assert.ok(readFileSync(pin, 'utf8').split('\n').includes('WorkingDirectory=' + original));
});

for (const outcome of ['healthy', 'start-fails', 'wrong-cwd']) {
  test(`rollback when the previous service has stopped uses the restored unit (${outcome})`, t => {
    const { home, state, clone, upstream, advanceUpstream, runUpdater } = makeFixture(t);
    const original = join(clone, 'apps/workbench');
    const snapshot = checkoutBytes(clone);
    // The candidate stopped the old service and failed before a replacement could listen.
    writeFileSync(join(upstream, 'apps/workbench/scripts/restart.sh'), `#!/usr/bin/env sh
touch "$LOOPX_WORKBENCH_TEST_STATE/no-pid"
if [ -f "$LOOPX_WORKBENCH_TEST_STATE/wrong-cwd" ]; then
  echo "$HOME" >"$LOOPX_WORKBENCH_TEST_STATE/running-cwd"
fi
exit 1
`);
    advanceUpstream('failed-after-stop');
    if (outcome !== 'healthy') writeFileSync(join(state, outcome), '');
    const result = runUpdater(clone);
    const calls = readFileSync(join(state, 'systemctl.log'), 'utf8').trim().split('\n');
    const start = calls.indexOf('--user start loopx-workbench');
    assert.ok(start > calls.lastIndexOf('--user daemon-reload'), result.stdout);
    assert.equal(calls.filter(line => line === '--user start loopx-workbench').length, 1);
    assert.equal(existsSync(join(state, 'restart.log')), false, 'no legacy restart polls on a stopped unit');
    assert.deepEqual(checkoutBytes(clone), snapshot);
    const pin = join(home, '.config/systemd/user/loopx-workbench.service.d/90-loopx-workbench-release.conf');
    assert.ok(readFileSync(pin, 'utf8').split('\n').includes('WorkingDirectory=' + original));
    if (outcome === 'healthy') {
      assert.match(result.stdout, /^fail the switch failed; back on workbench$/m, result.stdout);
      assert.equal(readFileSync(join(state, 'health.log'), 'utf8').trim(), 'check');
    } else {
      assert.match(result.stdout, /^fail .*rollback failed/m);
      assert.doesNotMatch(result.stdout, /back on |rolled back/);
    }
  });
}
