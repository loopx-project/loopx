"""Verify installed release artifacts against a real loopback model."""
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import signal
import socket
import subprocess
import sys
import time
from urllib.request import ProxyHandler, Request, build_opener


LAB = Path(__file__).resolve().parent
ARCHIVE_SOURCE = '3fa8c026a8204f6dfb56a57c0055e38fc1f3b745'
ARCHIVE_TREE = '26aebcf6a63350c5c793a80d7eb075df04d10196'
CORE_SHA = '0283f3512d497002e06ceacd045d8e4d6422164a8cc2bcf86fabd96166a7fa3c'
MODEL = 'qwen3:0.6b'
MODEL_DIGEST = '7df6b6e09427a769808717c0a93cadc4ae99ed4eb8bf5ca557c90846becea435'
MODEL_VERSION = '0.40.17'
PHASES = ('init', 'continue', 'recover')
STOP_RUNTIMES = '''
from pathlib import Path
import sys
from loopx.control_plane.effect_runtime import _read_info, _runtime_dir, _stop_effect_runtime
namespace, temp = _runtime_dir().resolve(), Path(sys.argv[1]).resolve()
assert namespace.parent == temp
for locator in sorted(namespace.glob('runtime-*.json')):
    assert not locator.is_symlink()
    info = _read_info(locator, fingerprint=None)
    if info is None:
        continue
    assert locator.name == f"runtime-{info['fingerprint'][:16]}.json"
    assert _stop_effect_runtime(locator, info, timeout=15, wait_for_process_exit=True)['status'] == 'stopped'
'''


def wheel_hashes(wheelhouse, layout):
    expected = {row['file']: row['sha256'] for row in (*layout['product'].values(), *layout['dependencies'].values())}
    actual = {path.name: sha256(path.read_bytes()).hexdigest() for path in wheelhouse.glob('*.whl')}
    assert len(layout['product']) == 9 and len(actual) == 11 and expected == actual
    assert layout['source'] == ARCHIVE_SOURCE and layout['tree'] == ARCHIVE_TREE
    assert layout['product']['loopx-core']['sha256'] == CORE_SHA
    return actual


def announce(value):
    print(json.dumps(value), flush=True)


def finder(stage):
    choices = [path for path in stage.rglob('ollama') if path.is_file() and os.access(path, os.X_OK)]
    [path] = choices
    return path


def request(port, endpoint, *, payload=None, timeout=5):
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {'Content-Type': 'application/json'} if data is not None else {}
    with build_opener(ProxyHandler({})).open(Request(f'http://127.0.0.1:{port}{endpoint}', data=data,
                                                   headers=headers), timeout=timeout) as response:
        return json.load(response)


def readiness(server, port):
    deadline = time.monotonic() + 35
    while server.poll() is None and time.monotonic() < deadline:
        try:
            return request(port, '/api/version', timeout=2)
        except (OSError, ValueError):
            time.sleep(0.2)
    raise RuntimeError('The pinned Ollama process did not open its isolated loopback endpoint')


def install(lane, wheelhouse):
    venv = LAB / f'env-{lane}'
    subprocess.run([sys.executable, '-I', '-m', 'venv', str(venv)], check=True, timeout=90)
    python = venv / 'bin/python'
    pip = [str(python), '-m', 'pip', '--disable-pip-version-check']
    package = 'loopx-core' if lane == 'bare' else 'loopx'
    subprocess.run([*pip, 'install', '--no-index', '--only-binary=:all:', '--find-links', str(wheelhouse),
                    f'{package}==2.4.1'], check=True, timeout=90)
    subprocess.run([*pip, 'check'], check=True, timeout=60)
    return python


def scope(root):
    return {'PATH': os.environ['PATH'], 'HOME': str(root / 'home'), 'TMPDIR': str(root / 'temp'),
            'TMP': str(root / 'temp'), 'TEMP': str(root / 'temp'), 'LOOPX_USAGE_PING': '0'}


def stop(python, target):
    if (target / 'temp').is_dir() and list((target / 'temp').glob('loopx-effect-runtime-*/runtime-*.json')):
        subprocess.run([str(python), '-I', '-c', STOP_RUNTIMES, str(target / 'temp')],
                       cwd=target, env=scope(target), check=True, timeout=65)


def doctor(lane, python):
    root = LAB / f'doctor-{lane}'
    root.mkdir()
    for name in ['home', 'temp', 'runtime']:
        (root / name).mkdir()
    registry = root / 'registry.json'
    registry.write_text(json.dumps({'schema_version': '0.1', 'common_runtime_root': str(root / 'runtime'), 'goals': []}) + '\n')
    before = registry.read_bytes()
    try:
        report = subprocess.run([str(python.with_name('loopx')), '--registry', str(registry), '--format', 'json',
                                 'doctor', '--installation-only', '--deep'], env=scope(root), cwd=root,
                                capture_output=True, check=False, timeout=100)
        value = json.loads(report.stdout)
        assert report.returncode == 0 and value['ok'], [check['id'] for check in value['checks'] if not check['ok']]
        assert registry.read_bytes() == before
        identity = value['service_runtime_identity']
        assert identity['package_version'] == '2.4.1' and identity['package_fingerprint'].startswith('sha256:')
        companions = sorted(row['distribution'] for row in value.get('companion_distributions', []) if row['installed'] and row['ready'])
        if lane == 'complete':
            assert identity['package_fingerprint'] == 'sha256:40e06ad00aa4f77902953ab2dd701a4011f9e96eac9990a3dba714822a3359af'
            assert len(companions) == 7
        else:
            assert not companions
        return {'identity': identity, 'ready_companions': companions}
    finally:
        stop(python, root)


def run_trial(lane, python):
    target = LAB / lane
    try:
        for phase in PHASES:
            announce({'stage': 'managed_trial', 'lane': lane, 'phase': phase})
            subprocess.run([str(python), '-I', str(LAB / 'portable-trial.py'), lane, phase],
                           cwd=LAB, check=True, timeout=320)
        proof = json.loads((target / 'proof.json').read_bytes())
        assert proof['same_todo'] and proof['model_calls'] == proof['independent_checks'] == 3
        assert proof['storage']['provider'] == 'sqlite' and proof['storage']['handoff_mode'] == 'hard_lease'
        assert proof['crash_after_typed_result']['same_turn_resumed'] and not proof['crash_after_typed_result']['host_reinvoked']
        assert proof['stale_context']['binding_rejected'] and proof['replay']['additional_spend'] == 0
        assert proof['sqlite_integrity'] == 'ok'
        return {key: proof[key] for key in ('same_todo', 'independent_checks', 'model_calls', 'first_and_unchanged',
                'revised', 'crash_after_typed_result', 'stale_context', 'replay', 'sqlite_integrity')}
    finally:
        stop(python, target)


def stop_server(server):
    if server.poll() is not None:
        return
    try:
        os.killpg(server.pid, signal.SIGTERM)
        server.wait(timeout=8)
    except ProcessLookupError:
        server.wait(timeout=5)
    except subprocess.TimeoutExpired:
        os.killpg(server.pid, signal.SIGKILL)
        server.wait(timeout=5)


def main():
    assert (LAB / '.owned').read_text().strip() == 'rfc-live-turn-fixture'
    wheelhouse, engine, receipt = map(lambda value: Path(value).resolve(), sys.argv[1:])
    layout = json.loads((wheelhouse / 'layout.json').read_bytes())
    hashes = wheel_hashes(wheelhouse, layout)
    announced_model = LAB / 'ollama-models'
    ollama_home = LAB / 'ollama-home'
    ollama_home.mkdir()
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    (LAB / 'model-port').write_text(str(port) + '\n')
    env = {'PATH': os.environ['PATH'], 'HOME': str(ollama_home), 'OLLAMA_HOST': f'127.0.0.1:{port}',
           'OLLAMA_MODELS': str(announced_model), 'OLLAMA_NO_CLOUD': '1', 'OLLAMA_NUM_PARALLEL': '1',
           'OLLAMA_MAX_LOADED_MODELS': '1'}
    with (LAB / 'model-server.log').open('wb') as log:
        binary = finder(engine)
        server = subprocess.Popen([str(binary), 'serve'], env=env, stdout=log, stderr=log, start_new_session=True)
        try:
            assert readiness(server, port)['version'] == MODEL_VERSION
            subprocess.run([str(binary), 'pull', MODEL], env=env, check=True, timeout=300,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            [model] = [row for row in request(port, '/api/tags')['models'] if row['name'] == MODEL]
            assert model['digest'] == MODEL_DIGEST
            announce({'stage': 'verified_inputs', 'wheel_count': len(hashes), 'source': layout['source'],
                      'model': MODEL, 'model_digest': MODEL_DIGEST, 'model_engine': MODEL_VERSION})
            results = {}
            for lane in ['bare', 'complete']:
                python = install(lane, wheelhouse)
                installed = doctor(lane, python)
                proof = run_trial(lane, python)
                devices = request(port, '/api/ps').get('models', [])
                results[lane] = {'doctor': installed, 'managed_turn': proof,
                    'model_placement': [{'name': item['name'], 'size': item['size'], 'size_vram': item.get('size_vram')}
                                        for item in devices]}
                payload = request(port, '/api/generate', payload={'model': MODEL, 'keep_alive': 0}, timeout=20)
                assert payload['done']
            result = {'ok': True, 'source': layout['source'], 'tree': layout['tree'], 'wheel_sha256': hashes,
                      'platform': platform.platform(), 'python': platform.python_version(),
                      'node': subprocess.check_output(['node', '--version'], text=True).strip(),
                      'model': {'name': MODEL, 'digest': MODEL_DIGEST, 'size': model['size'], 'engine_version': MODEL_VERSION},
                      'hosts': results, 'provider_route': 'loopback', 'scenario': 'generic-cli / SQLite hard lease'}
        except Exception:
            announce({'stage': 'qualification_failed', 'server_running': server.poll() is None})
            raise
        finally:
            stop_server(server)
    receipt.write_text(json.dumps(result, indent=2) + '\n')
    announce({'stage': 'completed', 'lanes': sorted(results), 'model_calls': sum(
               row['managed_turn']['model_calls'] for row in results.values()), 'provider_stopped': server.poll() is not None})


if __name__ == '__main__':
    main()
