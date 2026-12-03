"""Check the canary timeout boundary with genuine Windows pipe ownership."""
from pathlib import Path
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time


WITNESS = 'The descendant is holding the canary pipes.'
WAIT = 18
TIMEOUT = 4
LEADER = '''
from pathlib import Path
import json
import os
import subprocess
import sys
import time

case = Path(os.environ['LOOPX_NATIVE_TIMEOUT_CASE'])
if sys.argv[1] == 'worker':
    fixture = Path(os.environ['TEMP'])
    (fixture / 'witness.txt').write_text('The descendant is holding the canary pipes.', encoding='utf-8')
    print('Child wrote a witness after inheriting stdout.', flush=True)
    (case / 'child-ready.json').write_text(
        json.dumps({'pid': os.getpid(), 'fixture': str(fixture)}), encoding='utf-8',
    )
    deadline = time.monotonic() + int(sys.argv[2])
    while not (case / 'stop').is_file() and time.monotonic() < deadline:
        time.sleep(0.04)
    (case / 'child-released').touch()
    sys.exit(0)

child = subprocess.Popen([sys.executable, __file__, 'worker', sys.argv[2]],
                         stdout=sys.stdout, stderr=sys.stderr, stdin=subprocess.DEVNULL)
deadline = time.monotonic() + 3
while not (case / 'child-ready.json').is_file() and time.monotonic() < deadline:
    time.sleep(0.02)
if not (case / 'child-ready.json').is_file():
    raise RuntimeError('The child did not take ownership of the pipe')
if sys.argv[1] == 'orphan':
    (case / 'leader-exiting').write_text(str(os.getpid()), encoding='utf-8')
else:
    child.wait(timeout=int(sys.argv[2]) + 2)
'''


def wait_exit(pid, is_alive, *, seconds=5):
    deadline = time.monotonic() + seconds
    while is_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.04)
    return not is_alive(pid)


def observe(runner, is_alive, root, mode, expected):
    case = root / mode
    case.mkdir()
    os.environ['LOOPX_NATIVE_TIMEOUT_CASE'] = str(case)
    command = shlex.join(['python3', 'examples/native_timeout.py', mode, str(WAIT)])
    ready = None
    try:
        result = runner.run_canary_smoke_check({'command': command}, repo_root=root,
                                               timeout_seconds=TIMEOUT)
        ready = json.loads((case / 'child-ready.json').read_bytes())
        fixture = Path(ready['fixture']).resolve()
        assert fixture.parent == root and fixture.name.startswith('loopx-smoke-')
        reason = result.get('reason') or ''
        proof = {
            'case': mode, 'status': result['status'], 'duration_seconds': result['duration_seconds'],
            'original_timeout_seconds': TIMEOUT, 'fixture_retained': fixture.is_dir(),
            'witness_retained': (fixture / 'witness.txt').is_file(),
            'runtime_child_still_alive': is_alive(ready['pid']),
            'retained_after_uncertain_exit': 'cleanup unconfirmed after leader exit' in reason,
            'stdout_tail_nonempty': bool(result.get('stdout_tail')),
        }
        assert result['status'] == 'timed_out' and not result['ok'] and result['returncode'] is None
        if mode == 'orphan':
            leader = int((case / 'leader-exiting').read_text())
            assert not is_alive(leader)
            if expected == 'candidate':
                assert proof['witness_retained'] and proof['runtime_child_still_alive']
                assert proof['retained_after_uncertain_exit']
                assert (fixture / 'witness.txt').read_text(encoding='utf-8') == WITNESS
            else:
                assert not proof['fixture_retained'] and not proof['runtime_child_still_alive']
                assert not proof['retained_after_uncertain_exit']
        else:
            assert not proof['fixture_retained'] and not proof['runtime_child_still_alive']
            assert not proof['retained_after_uncertain_exit']
        return proof
    finally:
        (case / 'stop').touch()
        if ready is not None:
            assert wait_exit(ready['pid'], is_alive), 'fixture child did not exit after release'


def main():
    checkout, receipt, expected = (Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3])
    assert sys.platform == 'win32' and expected in {'baseline', 'candidate'}
    sys.path.insert(0, str(checkout))
    from loopx.canary import runner
    from loopx.file_lock import process_is_alive

    head, tree = subprocess.check_output(['git', 'rev-parse', 'HEAD', 'HEAD^{tree}'],
                                         cwd=checkout, text=True).splitlines()
    assert head == sys.argv[4] and Path(runner.__file__).resolve().is_relative_to(checkout)
    with tempfile.TemporaryDirectory(prefix='lx-native-pipes-', dir=receipt.parent) as temp:
        root = Path(temp).resolve()
        original_temp = tempfile.tempdir
        tempfile.tempdir = str(root)
        try:
            examples = root / 'examples'
            examples.mkdir()
            (examples / 'native_timeout.py').write_text(LEADER, encoding='utf-8')
            cases = [observe(runner, process_is_alive, root, mode, expected) for mode in ('orphan', 'live-tree')]
        finally:
            tempfile.tempdir = original_temp
            os.environ.pop('LOOPX_NATIVE_TIMEOUT_CASE', None)
    payload = {'head': head, 'tree': tree, 'mode': expected, 'platform': sys.platform,
               'python': sys.version.split()[0], 'cases': cases, 'fixture_cleaned': not root.exists()}
    assert payload['fixture_cleaned']
    receipt.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(payload))


if __name__ == '__main__':
    main()
