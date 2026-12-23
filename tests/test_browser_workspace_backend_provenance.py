"""Browser launchers select a package source without installing or borrowing one."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import venv

import pytest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node is required by browser smokes")
LAUNCH = """
import {spawnSync} from 'node:child_process';
import {testPythonCommand} from './scripts/test-python.mjs';
const plan = testPythonCommand(process.argv[1]);
const result = spawnSync(plan.command, plan.args, {encoding:'utf8', timeout:30000});
process.stdout.write(result.stdout ?? '');
process.stderr.write(result.stderr ?? '');
process.exit(result.status ?? 1);
"""


@pytest.fixture
def bare_python(tmp_path: Path) -> Path:
    target = tmp_path / "python environment"
    venv.EnvBuilder(with_pip=False).create(target)
    python = target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    probe = subprocess.run(
        [str(python), "-I", "-c", "import importlib.util; assert importlib.util.find_spec('loopx') is None"],
        check=True, capture_output=True, text=True,
    )
    assert probe.stdout == ""
    return python


def environment(python: Path, tmp_path: Path, *, installed: bool = False) -> dict[str, str]:
    env = dict(os.environ)
    for key in ("PYTHONPATH", "PYTHONHOME", "LOOPX_TEST_PYTHON", "LOOPX_PYTHON_BIN", "LOOPX_PYTHON", "VIRTUAL_ENV"):
        env.pop(key, None)
    env["LOOPX_PYTHON_BIN" if installed else "LOOPX_TEST_PYTHON"] = str(python)
    env.update(TMPDIR=str(tmp_path), TEMP=str(tmp_path), TMP=str(tmp_path))
    return env


def launch(code: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    assert NODE is not None
    return subprocess.run(
        [NODE, "--input-type=module", "-e", LAUNCH, code],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=40,
    )


def test_source_backend_uses_selected_bare_interpreter(bare_python: Path, tmp_path: Path) -> None:
    result = launch(
        "import json; from loopx.chat.server import ChatHTTPServer; "
        "print(json.dumps({'python':sys.executable,'package':loopx.__file__}))",
        environment(bare_python, tmp_path),
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert Path(observed["python"]) == bare_python
    assert Path(observed["package"]).resolve() == ROOT / "loopx/__init__.py"


def test_installed_profile_missing_package_cannot_borrow_checkout(bare_python: Path, tmp_path: Path) -> None:
    env = environment(bare_python, tmp_path, installed=True)
    env["PYTHONPATH"] = str(ROOT)
    result = launch("print('unexpected backend startup')", env)
    assert result.returncode != 0
    assert "ModuleNotFoundError: No module named 'loopx'" in result.stderr
    assert "unexpected backend startup" not in result.stdout


@pytest.mark.parametrize("scenario,export", [
    ("first-goal-home-live", "firstGoalHomeLiveScenario"),
    ("goal-draft-live", "goalDraftLiveScenario"),
    ("runtime-readiness-live", "runtimeReadinessLiveScenario"),
    ("goal-suggestions-live", "goalSuggestionsLiveScenario"),
    ("since-you-looked-live", "sinceYouLookedLiveScenario"),
    ("attention-notifications-live", "attentionNotificationsLiveScenario"),
    ("goal-workspace-create", "goalWorkspaceCreateScenario"),
    ("conversation-image-request", "conversationImageRequestScenario"),
    ("goal-outcome-recovery", None),
    ("goal-acceptance-oracle", None),
    ("managed-agent-sessions", "managedAgentSessionsScenario"),
    ("confirmed-operations", "confirmedOperationsScenario"),
    ("completed-history-isolation", "completedHistoryIsolationScenario"),
    ("report-download", "reportDownloadScenario"),
])
@pytest.mark.parametrize("installed", [False, True])
def test_live_scenario_backend_package_origin(
    bare_python: Path, tmp_path: Path, scenario: str, export: str | None, installed: bool,
) -> None:
    # Exercise each actual caller's command and environment. Substitute only
    # the backend body with an import probe, avoiding servers and model hosts.
    probe = tmp_path / "backend probe.py"
    probe.write_text("import loopx; print(loopx.__file__)\n", encoding="utf-8")
    runner = """
import cp from 'node:child_process';
import {syncBuiltinESMExports} from 'node:module';
import {resolve} from 'node:path';
const backend = ['first-goal-home-live', 'goal-draft-live'].includes(process.argv[1])
  ? 'fresh-install' : process.argv[1] === 'runtime-readiness-live'
    ? 'runtime-readiness' : 'goal-workspace-todo';
const script = resolve('examples/personal-workspace-browser', ['conversation-image-request', 'confirmed-operations'].includes(process.argv[1])
  ? 'confirmed-operation-fixtures.py' : process.argv[1] === 'goal-outcome-recovery'
    ? 'goal-outcome-backend.py' : process.argv[1] === 'goal-acceptance-oracle'
      ? 'goal-acceptance-oracle-backend.py' : process.argv[1] === 'report-download'
        ? 'report_download_fixture.py' : process.argv[1] === 'completed-history-isolation'
        ? 'completed_history_fixture.py' : process.argv[1] === 'managed-agent-sessions'
      ? 'managed_agent_fixture.py' : `${backend}-backend.py`);
const probe = process.argv[3];
const stop = new Error('captured backend');
let observed;
cp.spawn = (command, args, options) => {
  const replaced = args.map(arg => arg === script || arg === script.slice(process.cwd().length + 1) ? probe
    : arg.replace(JSON.stringify(script), JSON.stringify(probe)));
  if (JSON.stringify(args) === JSON.stringify(replaced)) throw new Error('Backend script not found');
  observed = cp.spawnSync(command, replaced, {...options, stdio:'pipe', encoding:'utf8', timeout:10000});
  throw stop;
};
cp.execFileSync = cp.spawn;
syncBuiltinESMExports();
try {
  const module = await import(`./examples/personal-workspace-browser/${process.argv[1]}.mjs`);
  if (process.argv[2]) await module[process.argv[2]].run({});
} catch (error) {if (error !== stop) throw error;}
if (!observed) throw new Error('No backend was launched');
console.log(JSON.stringify({status:observed.status, stdout:observed.stdout, stderr:observed.stderr}));
"""
    env = environment(bare_python, tmp_path, installed=installed)
    env["PYTHONPATH"] = str(ROOT)
    result = subprocess.run(
        [NODE, "--input-type=module", "-e", runner, scenario, export or "", str(probe)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    if installed:
        assert observed["status"] != 0, observed
        assert "ModuleNotFoundError: No module named 'loopx'" in observed["stderr"]
    else:
        assert observed["status"] == 0, observed
        assert Path(observed["stdout"].strip()).resolve() == ROOT / "loopx/__init__.py"


@pytest.mark.parametrize("editable", [False, True])
def test_installed_profile_package_origin(bare_python: Path, tmp_path: Path, editable: bool) -> None:
    # Minimal import fixture tests the loader, not installed product acceptance.
    probe = subprocess.run(
        [str(bare_python), "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))"],
        check=True, capture_output=True, text=True,
    )
    site = Path(probe.stdout.strip())
    if editable:
        (site / "checkout.pth").write_text(str(ROOT) + "\n", encoding="utf-8")
    else:
        package = site / "loopx"
        package.mkdir()
        (package / "__init__.py").write_text("marker = 'installed-only'\n", encoding="utf-8")
    result = launch("print(loopx.marker)", environment(bare_python, tmp_path, installed=True))
    if editable:
        assert result.returncode != 0
        assert "wrong LoopX package source" in result.stderr
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "installed-only"


def test_source_profile_ignores_foreign_pythonpath(bare_python: Path, tmp_path: Path) -> None:
    foreign = tmp_path / "foreign"
    (foreign / "loopx").mkdir(parents=True)
    (foreign / "loopx/__init__.py").write_text("raise RuntimeError('foreign package imported')\n", encoding="utf-8")
    env = environment(bare_python, tmp_path)
    env["PYTHONPATH"] = str(foreign)
    result = launch("print(loopx.__file__)", env)
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).resolve() == ROOT / "loopx/__init__.py"


def test_chat_action_fixture_preserves_selected_import_path(bare_python: Path, tmp_path: Path) -> None:
    result = launch(
        "import runpy; before = list(sys.path); "
        f"fixture = runpy.run_path({str(ROOT / 'examples/loopx-chat-actions-smoke.py')!r}); "
        "assert sys.path == before, 'Fixture changed the selected package search path'; "
        "assert callable(fixture['write_registry_fixture'])",
        environment(bare_python, tmp_path),
    )
    assert result.returncode == 0, result.stderr


def test_real_workspace_backend_http_from_bare_python(bare_python: Path, tmp_path: Path) -> None:
    assert NODE is not None
    code = f"""
import runpy
sys.argv = [{str(ROOT / 'examples/personal-workspace-browser/goal-workspace-backend.py')!r}, {str(tmp_path)!r}]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
    runner = """
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {createInterface} from 'node:readline';
import {testPythonCommand} from './scripts/test-python.mjs';
const plan = testPythonCommand(process.argv[1]);
const child = spawn(plan.command, plan.args, {stdio:['ignore','pipe','pipe']});
const exited = once(child, 'exit');
const lines = createInterface({input:child.stdout});
let diagnostic = '';
child.stderr.on('data', chunk => {diagnostic += chunk;});
let timer;
try {
  const ready = await Promise.race([
    once(lines, 'line').then(([line]) => JSON.parse(line)),
    exited.then(() => {throw new Error(diagnostic || 'Backend exited before readiness');}),
    new Promise((_, reject) => {timer = setTimeout(() => reject(new Error('Backend readiness timeout')), 30000);}),
  ]);
  const response = await fetch(`http://127.0.0.1:${ready.port}/api/actions`);
  console.log(JSON.stringify({status:response.status, body:await response.json(), pid:child.pid}));
} finally {
  clearTimeout(timer);
  lines.close();
  child.kill('SIGTERM');
  const stopTimer = setTimeout(() => child.kill('SIGKILL'), 5000);
  try {await exited;} finally {clearTimeout(stopTimer);}
}
"""
    result = subprocess.run(
        [NODE, "--input-type=module", "-e", runner, code], cwd=ROOT,
        env=environment(bare_python, tmp_path), capture_output=True, text=True, timeout=40,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed["status"] == 200
    assert observed["body"]["ok"] is True
    assert observed["pid"] != os.getpid()


@pytest.mark.parametrize("explicit", [False, True])
def test_research_history_owner_ignores_foreign_pythonpath(
    bare_python: Path, tmp_path: Path, explicit: bool,
) -> None:
    assert NODE is not None
    foreign = tmp_path / "foreign"
    (foreign / "loopx").mkdir(parents=True)
    (foreign / "loopx/__init__.py").write_text(
        "raise RuntimeError('foreign research owner package imported')\n", encoding="utf-8",
    )
    from tests.legacy_dashboard_paths import legacy_dashboard_dir

    captures = legacy_dashboard_dir(ROOT) / "src/data/fixtures"
    names = ["edgebench-research-history.json", "edgebench-graph-checkpoint-history.json",
             "edgebench-ad-checkpoint-history.json"]
    selected = [captures / "edgebench-grid-context-on-20261103-history.json"]
    if explicit:
        destination = tmp_path / "source captures '引用'"
        destination.mkdir()
        selected = []
        for name in reversed(names[:2]):
            target = destination / name
            shutil.copyfile(captures / name, target)
            selected.append(target)
    expected = [json.loads(path.read_bytes()) for path in selected]
    # These ordinary captures contain no analysis providers or model dispatch.
    assert all(not capture.get("analyses") for capture in expected)
    runner = """
import assert from 'node:assert/strict';
import {startHistoryOwner} from './examples/personal-workspace-browser/research-history.mjs';
const owner = await startHistoryOwner(JSON.parse(process.argv[1]));
let response, body;
try {
  response = await fetch(`${owner.base}/fixture/readback`);
  body = await response.json();
} finally {await owner.close();}
await assert.rejects(fetch(`${owner.base}/fixture/readback`, {signal:AbortSignal.timeout(1000)}));
console.log(JSON.stringify({status:response.status, body, goal_ids:owner.goal_ids,
  goal_id:owner.goal_id, event_count:owner.event_count, closed:true}));
"""
    with tempfile.TemporaryDirectory(prefix="owner-", dir=tmp_path) as runtime_temp:
        env = environment(bare_python, Path(runtime_temp))
        env["PYTHONPATH"] = str(foreign)
        try:
            result = subprocess.run(
                [NODE, "--input-type=module", "-e", runner,
                 json.dumps([str(path) for path in selected] if explicit else None)],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=40,
            )
        finally:
            # Windows hard-terminates the HTTP owner; retire only this test's
            # isolated Effect runtime before removing its temporary namespace.
            cleanup = launch(
                "from loopx.control_plane.effect_runtime import restart_effect_runtime; "
                "restart_effect_runtime(wait_for_exit=True)", env,
            )
            assert cleanup.returncode == 0, cleanup.stderr
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed["status"] == 200
    assert observed["goal_ids"] == [capture["goal_id"] for capture in expected]
    assert observed["goal_id"] == expected[0]["goal_id"]
    assert observed["event_count"] == sum(len(capture["events"]) for capture in expected)
    assert observed["body"]["ok"] is True
    assert observed["body"]["source_unchanged"] is True
    assert observed["body"]["mutation_attempts"] == 0
    assert observed["body"]["history_reads"] == 0
    assert list(observed["body"]["fixtures"]) == observed["goal_ids"]
    assert observed["closed"] is True


@pytest.mark.parametrize("scenario", ["blocked-reason-readback", "monitor-readback"])
@pytest.mark.parametrize("installed", [False, True])
def test_backend_and_nested_cli_keep_the_same_package(bare_python: Path, tmp_path: Path, installed: bool, scenario: str) -> None:
    # Probe the actual parent and nested command plans, not the server body.
    # An installed package stub makes a checkout fallback observable in the child.
    probe = subprocess.run([str(bare_python), "-I", "-c",
        "import sysconfig; print(sysconfig.get_path('purelib'))"],
        check=True, capture_output=True, text=True)
    package = Path(probe.stdout.strip()) / "loopx"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    runner = """
import cp from 'node:child_process';
import {syncBuiltinESMExports} from 'node:module';
const stop = new Error('captured backend');
let observed;
cp.spawn = (command, args, options) => {
  const selected = [...args];
  const index = selected.indexOf('-c') + 1;
  const marker = process.argv[1] === 'monitor-readback'
    ? 'import json, runpy, signal, subprocess, sys' : 'import json, os, runpy, signal, subprocess, sys';
  selected[index] = selected[index].split(marker)[0] + `
import json, subprocess
nested = json.loads(sys.argv[${process.argv[1] === 'monitor-readback' ? 2 : 3}])
nested[nested.index('-c') + 1] = nested[nested.index('-c') + 1].replace('from loopx.entrypoint import main; main()', 'print(loopx.__file__)')
child = subprocess.run(nested, capture_output=True, text=True)
assert child.returncode == 0, child.stderr
print(json.dumps({'parent':loopx.__file__, 'child':child.stdout.strip()}))
`;
  observed = cp.spawnSync(command, selected, {...options, stdio:'pipe', encoding:'utf8', timeout:10000});
  throw stop;
};
syncBuiltinESMExports();
const module = await import(`./examples/personal-workspace-browser/${process.argv[1]}.mjs`);
const scenario = process.argv[1] === 'monitor-readback' ? module.monitorReadbackScenario : module.blockedReasonReadbackScenario;
try {await scenario.run({});} catch (error) {if (error !== stop) throw error;}
if (!observed || observed.status !== 0) throw new Error(observed?.stderr ?? 'Backend not launched');
process.stdout.write(observed.stdout);
"""
    env = environment(bare_python, tmp_path, installed=installed)
    env["PYTHONPATH"] = str(ROOT)
    result = subprocess.run([NODE, "--input-type=module", "-e", runner, scenario], cwd=ROOT,
        env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    expected = (package if installed else ROOT / "loopx") / "__init__.py"
    assert Path(observed["parent"]).resolve() == expected.resolve()
    assert Path(observed["child"]).resolve() == expected.resolve()


def test_chat_runtime_fixture_preserves_selected_import_path(bare_python: Path, tmp_path: Path) -> None:
    result = launch(
        "import runpy; before = list(sys.path); "
        f"fixture = runpy.run_path({str(ROOT / 'examples/loopx-chat-runtime-smoke.py')!r}); "
        "assert sys.path == before, 'Runtime fixture changed the selected package search path'; "
        "assert 'thread/resume' in fixture['FAKE_CODEX']",
        environment(bare_python, tmp_path),
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("scenario", ["configuration-backup", "goal-settings-backend", "automation-cadence", "monitor-readback"])
@pytest.mark.parametrize("installed", [False, True])
def test_inline_backend_package_origin(bare_python: Path, tmp_path: Path, installed: bool, scenario: str) -> None:
    runner = """
import cp from 'node:child_process';
import {syncBuiltinESMExports} from 'node:module';
const stop = new Error('captured backup backend');
let observed;
cp.spawn = (command, args, options) => {
  const selected = [...args];
  const index = selected.indexOf('-c') + 1;
  const marker = selected[index].indexOf(process.argv[1] === 'configuration-backup'
    ? 'import json,pathlib,sys,loopx,subprocess,os'
    : process.argv[1] === 'monitor-readback' ? 'import json, runpy, signal, subprocess, sys'
      : 'from loopx.chat.server import ChatHTTPServer, ChatRequestHandler');
  if(marker < 0) throw new Error('Backup backend not found');
  selected[index] = selected[index].slice(0, marker) + 'import loopx; print(loopx.__file__)';
  observed = cp.spawnSync(command, selected, {...options, stdio:'pipe', encoding:'utf8', timeout:10000});
  throw stop;
};
syncBuiltinESMExports();
const module = await import(`./examples/personal-workspace-browser/${process.argv[1]}.mjs`);
try {
  if(process.argv[1] === 'configuration-backup') await module.configurationBackupScenario.run({});
  else if(process.argv[1] === 'goal-settings-backend') await module.startAuthority();
  else if(process.argv[1] === 'automation-cadence') await module.startCadenceAuthority();
  else await module.monitorReadbackScenario.run({});
} catch(error) {if(error !== stop) throw error;}
if(!observed) throw new Error('No backup backend launched');
console.log(JSON.stringify({status:observed.status, stdout:observed.stdout, stderr:observed.stderr}));
"""
    env = environment(bare_python, tmp_path, installed=installed)
    env["PYTHONPATH"] = str(ROOT)
    result = subprocess.run([NODE, "--input-type=module", "-e", runner, scenario], cwd=ROOT,
        env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    if installed:
        assert observed["status"] != 0, observed
        assert "ModuleNotFoundError: No module named 'loopx'" in observed["stderr"]
    else:
        assert observed["status"] == 0, observed
        assert Path(observed["stdout"].strip()).resolve() == ROOT / "loopx/__init__.py"
