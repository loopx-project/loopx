from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _imported_after(code: str) -> set[str]:
    script = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        f"{code}\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )
    return set(json.loads(proc.stdout))


def test_dash_and_worker_bridge_cli_defer_heavy_runtime_imports() -> None:
    modules = _imported_after(
        "import loopx.cli_commands.dash\n"
        "import loopx.cli_commands.worker_bridge\n"
    )
    deferred = {
        "loopx.attached_session",
        "loopx.chat",
        "loopx.chat.store",
        "loopx.control_plane.coordination.local_authority",
        "loopx.dash_server",
        "loopx.presentation.projections.session_dash",
        "loopx.presentation.public_safety",
        "loopx.presentation.renderers.session_dash_html",
        "loopx.status",
    }
    assert deferred.isdisjoint(modules), sorted(deferred & modules)


def test_dash_cli_default_constants_match_dash_server() -> None:
    from loopx import dash_server
    from loopx.cli_commands import dash as dash_cli

    assert dash_cli.DEFAULT_DASH_HOST == dash_server.DEFAULT_DASH_HOST
    assert dash_cli.DEFAULT_DASH_PORT == dash_server.DEFAULT_DASH_PORT
    assert dash_cli.DEFAULT_DASH_REFRESH_SECONDS == dash_server.DEFAULT_DASH_REFRESH_SECONDS
