import os
import select
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path

import pytest

from loopx.hosts.dsh.context_pages import _attempt_directory


@pytest.mark.skipif(os.name != "posix", reason="private DSH pages use POSIX file locks")
def test_reclaim_killed_dsh_attempt_and_preserve_concurrent_reader(tmp_path):
    original = tmp_path / "original-turn.json"
    original.write_bytes(b'{"work":"original"}')
    worker = """
from pathlib import Path
import sys
from loopx.hosts.dsh.context_pages import _attempt_directory

with _attempt_directory(Path(sys.argv[1])) as attempt:
    page = attempt / "decision.json"
    page.write_bytes(b"original observation")
    print(page, flush=True)
    sys.stdin.readline()
    assert page.read_bytes() == b"original observation"
"""

    def spawn(stack):
        proc = stack.enter_context(subprocess.Popen(
            [sys.executable, "-c", worker, str(tmp_path)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        ))
        stack.callback(lambda: proc.kill() if proc.poll() is None else None)
        assert select.select([proc.stdout], [], [], 15)[0]
        path = Path(proc.stdout.readline().strip())
        assert path.is_file()
        return proc, path

    with ExitStack() as stack:
        interrupted, abandoned = spawn(stack)
        live, retained = spawn(stack)
        interrupted.kill()
        assert interrupted.wait(timeout=10) != 0 and abandoned.exists()

        with _attempt_directory(tmp_path) as next_attempt:
            assert not abandoned.parent.exists()
            assert retained.read_bytes() == b"original observation"
            assert original.read_bytes() == b'{"work":"original"}'
            assert next_attempt.is_dir()
        assert not next_attempt.exists()
        live.stdin.write("close\n")
        live.stdin.flush()
        assert live.wait(timeout=10) == 0 and not retained.parent.exists()
        assert list((tmp_path / ".dsh-context").iterdir()) == []
