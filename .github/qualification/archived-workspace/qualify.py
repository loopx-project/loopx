"""Run the installed Workspace and native App Server against a loopback model."""
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
from zipfile import ZipFile

from release_support import (
    LAB, MODEL, MODEL_DIGEST, MODEL_VERSION, announce, doctor, finder, install,
    readiness, request, stop, stop_server, wheel_hashes,
)


CHROME = Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')


def workspace_pair(wheelhouse, rebuilt):
    archived = wheelhouse / rebuilt.name
    assert rebuilt.name == 'loopx_workspace-2.4.1-py3-none-any.whl' and archived.is_file()
    with ZipFile(archived) as before, ZipFile(rebuilt) as after:
        before_paths = {entry.filename for entry in before.infolist() if not entry.is_dir()}
        after_paths = {entry.filename for entry in after.infolist() if not entry.is_dir()}
        common_code = {
            name for name in before_paths | after_paths
            if not name.startswith('loopx/web/chat/') and not name.endswith('.dist-info/RECORD')
        }
        assert common_code <= before_paths & after_paths, sorted(common_code - (before_paths & after_paths))
        changed = [name for name in sorted(common_code) if before.read(name) != after.read(name)]
        assert not changed, changed
        manifest = 'loopx/web/chat/bundle-manifest.json'
        assert before.read(manifest) != after.read(manifest)
    target = LAB / 'quota-overlay-wheels'
    target.mkdir()
    for wheel in sorted(wheelhouse.glob('*.whl')):
        (target / wheel.name).symlink_to(rebuilt if wheel == archived else wheel)
    return target, {
        'archived_workspace_sha256': sha256(archived.read_bytes()).hexdigest(),
        'rebuilt_workspace_sha256': sha256(rebuilt.read_bytes()).hexdigest(),
        'identical_non_asset_files': len(common_code),
        'identical_other_wheels': 10,
    }


def offline_app(python, quota_python, native, port):
    home = LAB / 'app-wrapper-home'
    home.mkdir()
    temporary = LAB / 'app-wrapper-tmp'
    temporary.mkdir()
    env = {'PATH': str(python.parent) + os.pathsep + os.environ['PATH'], 'HOME': str(home),
           'TMPDIR': str(temporary), 'TEMP': str(temporary), 'TMP': str(temporary),
           'LOOPX_USAGE_PING': '0', 'PYTHONUNBUFFERED': '1',
           'R2_CODEX_BIN': str(native), 'R2_CHROMIUM_PATH': str(CHROME),
           'R2_QUOTA_OVERLAY_PYTHON': str(quota_python)}
    (LAB / 'model-server.json').write_text(json.dumps({'base': f'http://127.0.0.1:{port}'}) + '\n')
    fixture = LAB / 'workspace-fixture'
    try:
        subprocess.run([str(python), '-B', str(LAB / 'r2_native_trial.py'), str(LAB)], cwd=LAB, env=env,
                       check=True, timeout=530)
        receipt = json.loads((fixture / 'receipt.json').read_bytes())
        logs = [json.loads(line) for line in (fixture / 'model-records.jsonl').read_text().splitlines()]
        stages = {'adopt_in_flight_correction', 'plan_revised_range', 'adopt_readback'}
        observed = [row for row in logs if row['stage'] in stages]
        assert {row['stage'] for row in observed} == stages and len(observed) == 3
        assert receipt['before_validation_managed_dispatch_count'] == 0 and receipt['quota_slot_spent'] == 1
        assert receipt['browser_readback']['native_turn_writes'] == 0 and receipt['browser_readback']['reload_readback']
        assert receipt['original_native_thread_both_turns'] and receipt['native_interrupt_status'] == 'interrupted'
        assert receipt['replay_same_receipt'] and receipt['final_result_read_back_in_browser']
        assert receipt['same_settled_receipt_in_both_installations']
        assert receipt['quota_overlay_browser']['native_turn_writes'] == 0
        return receipt, observed
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        for name in ('creation.log', 'resumed.log', 'replay.log', 'quota-overlay.log', 'native.stderr'):
            output = fixture / name
            if output.is_file():
                lines = output.read_text(errors='replace').splitlines()
                announce({'fixture_diagnostic': name, 'tail': '\n'.join(lines[-6:])[-1600:]})
        for name in ('browser.json', 'browser-steer.json', 'browser-readback.json', 'browser-quota-overlay.json'):
            output = fixture / name
            if output.is_file():
                info = json.loads(output.read_bytes())
                if info.get('error'):
                    announce({'fixture_diagnostic': name, 'error': info['error'][:700]})
        raise
    finally:
        stop(python, fixture)


def main():
    assert (LAB / '.owned').read_text().strip() == 'rfc-archived-workspace-fixture'
    wheelhouse, engine, native, rebuilt, build_proof, receipt = map(lambda value: Path(value).resolve(), sys.argv[1:])
    layout = json.loads((wheelhouse / 'layout.json').read_bytes())
    hashes = wheel_hashes(wheelhouse, layout)
    (LAB / 'source-head').write_text(layout['source'] + '\n')
    bundled_chrome = subprocess.check_output([str(CHROME), '--version'], text=True).strip()
    codex = subprocess.check_output([str(native), '--version'], text=True).strip()
    assert codex == 'codex-cli 0.172.0' and bundled_chrome.startswith('Google Chrome ')
    python = install('complete', wheelhouse)
    installed = doctor('complete', python)
    pair_wheels, pair = workspace_pair(wheelhouse, rebuilt)
    pair['source'] = json.loads(build_proof.read_bytes())
    quota_python = install('quota-overlay', pair_wheels)
    pair['installed'] = doctor('quota-overlay', quota_python)
    announce({'stage':'installed', 'archive_source':layout['source'], 'apps': [codex, bundled_chrome],
              'package_fingerprint':installed['identity']['package_fingerprint']})
    ollama_home = LAB / 'ollama-home'
    ollama_home.mkdir()
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    env = {'PATH': os.environ['PATH'], 'HOME': str(ollama_home), 'OLLAMA_HOST': f'127.0.0.1:{port}',
           'OLLAMA_MODELS': str(LAB / 'ollama-models'), 'OLLAMA_NO_CLOUD':'1',
           'OLLAMA_NUM_PARALLEL':'1', 'OLLAMA_MAX_LOADED_MODELS':'1'}
    with (LAB / 'model-server.log').open('wb') as log:
        binary = finder(engine)
        server = subprocess.Popen([str(binary), 'serve'], env=env, stdout=log, stderr=log, start_new_session=True)
        try:
            assert readiness(server, port)['version'] == MODEL_VERSION
            subprocess.run([str(binary), 'pull', MODEL], env=env, check=True, timeout=300,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            [model] = [row for row in request(port, '/api/tags')['models'] if row['name'] == MODEL]
            assert model['digest'] == MODEL_DIGEST
            announce({'stage':'verified_model', 'name':MODEL, 'sha256':MODEL_DIGEST})
            browser, model_metrics = offline_app(python, quota_python, native, port)
        finally:
            stop_server(server)
    result = {'ok':True, 'source':layout['source'], 'tree':layout['tree'], 'wheel_sha256':hashes,
              'platform':platform.platform(), 'python':platform.python_version(), 'apps': {'codex':codex, 'chrome':bundled_chrome},
              'node':subprocess.check_output(['node', '--version'], text=True).strip(),
              'model':{'name':MODEL, 'digest':MODEL_DIGEST, 'version':MODEL_VERSION}, 'install':installed,
              'native_browser_trial':browser, 'model_inference':model_metrics, 'quota_overlay':pair,
              'scope':'Browser-based Workspace with genuine Codex App Server and a synthetic goal'}
    receipt.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    announce({'stage':'complete', 'browser_replayed':browser['replay_same_receipt'],
              'archived_visible':browser['browser_readback']['quota_visible_zh'],
              'overlay_visible_zh':browser['quota_overlay_browser']['quota_visible_zh'],
              'overlay_visible_en':browser['quota_overlay_browser']['quota_visible_en']})


if __name__ == '__main__':
    main()
