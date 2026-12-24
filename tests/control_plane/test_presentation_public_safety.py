"""Public presentation paths are classified by the shared text owner."""

from __future__ import annotations

import pytest

from loopx import public_safe_text
from loopx.presentation import public_safety


def test_presentation_path_rules_are_owned_by_public_safe_text() -> None:
    assert (
        public_safety.LOCAL_PATH_PATTERNS
        is public_safe_text.PRESENTATION_LOCAL_PATH_PATTERNS
    )
    assert (
        public_safety.PUBLIC_BOUNDARY_PATTERNS
        is public_safe_text.PRESENTATION_PUBLIC_BOUNDARY_PATTERNS
    )


def test_importing_presentation_public_safety_does_not_eagerly_compile_patterns() -> None:
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[2]
    script = (
        "import json, sys\n"
        "import loopx.presentation.public_safety as ps\n"
        "pst = sys.modules.get('loopx.public_safe_text')\n"
        "compiled = [k for k in ('PRESENTATION_LOCAL_PATH_PATTERNS', 'PRESENTATION_PUBLIC_BOUNDARY_PATTERNS') "
        "if pst is not None and k in pst.__dict__]\n"
        "print(json.dumps({'public_safe_text_loaded': pst is not None, 'compiled': compiled, "
        "'boundary_ok': ps.public_safe_boundary()['raw_logs_recorded'] is False}))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(repo_root), "PYTHONSAFEPATH": "1"},
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(completed.stdout)
    assert payload == {
        "public_safe_text_loaded": False,
        "compiled": [],
        "boundary_ok": True,
    }


def test_public_safety_wildcard_exports_and_explicit_bindings_in_fresh_process() -> None:
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[2]
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(repo_root)
    env["PYTHONSAFEPATH"] = "1"

    wildcard_script = (
        "import json\n"
        "ns_cold = {}\n"
        "exec('from loopx.presentation.public_safety import *', ns_cold)\n"
        "import loopx.presentation.public_safety as ps\n"
        "ps.scan_public_boundary_text('plain prose')\n"
        "ns_warm = {}\n"
        "exec('from loopx.presentation.public_safety import *', ns_warm)\n"
        "cold_keys = sorted(k for k in ns_cold if k != '__builtins__')\n"
        "warm_keys = sorted(k for k in ns_warm if k != '__builtins__')\n"
        "print(json.dumps({'cold': cold_keys, 'warm': warm_keys}))\n"
    )
    wildcard_proc = subprocess.run(
        [sys.executable, "-c", wildcard_script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    wildcard_payload = json.loads(wildcard_proc.stdout)
    expected_exports = sorted(public_safety.__all__)
    assert wildcard_payload == {"cold": expected_exports, "warm": expected_exports}
    assert "LOCAL_PATH_PATTERNS" in expected_exports
    assert "PUBLIC_BOUNDARY_PATTERNS" in expected_exports

    override_script = (
        "import json\n"
        "import loopx.presentation.public_safety as ps\n"
        "ps.PUBLIC_BOUNDARY_PATTERNS = None\n"
        "try:\n"
        "    ps.scan_public_boundary_text('plain text')\n"
        "    scan_none_error = None\n"
        "except TypeError:\n"
        "    scan_none_error = 'TypeError'\n"
        "scan_none_preserved = ps.PUBLIC_BOUNDARY_PATTERNS is None\n"
        "ps.PUBLIC_BOUNDARY_PATTERNS = ()\n"
        "scan_empty = ps.scan_public_boundary_text('/Users/alice/secret.txt')\n"
        "ps.LOCAL_PATH_PATTERNS = None\n"
        "try:\n"
        "    ps.redact_public_text('/Users/alice/secret.txt', limit=100)\n"
        "    redact_none_error = None\n"
        "except TypeError:\n"
        "    redact_none_error = 'TypeError'\n"
        "redact_none_preserved = ps.LOCAL_PATH_PATTERNS is None\n"
        "ps.LOCAL_PATH_PATTERNS = ()\n"
        "redact_empty = ps.redact_public_text('/Users/alice/secret.txt', limit=100)\n"
        "print(json.dumps({\n"
        "    'scan_none_error': scan_none_error,\n"
        "    'scan_none_preserved': scan_none_preserved,\n"
        "    'scan_empty': scan_empty,\n"
        "    'redact_none_error': redact_none_error,\n"
        "    'redact_none_preserved': redact_none_preserved,\n"
        "    'redact_empty': redact_empty,\n"
        "}))\n"
    )
    override_proc = subprocess.run(
        [sys.executable, "-c", override_script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    override_payload = json.loads(override_proc.stdout)
    assert override_payload == {
        "scan_none_error": "TypeError",
        "scan_none_preserved": True,
        "scan_empty": {"ok": True, "warnings": []},
        "redact_none_error": "TypeError",
        "redact_none_preserved": True,
        "redact_empty": "/Users/alice/secret.txt",
    }


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\alice\goal.md",
        r"\\fileserver\share\goal.md",
        r"path:C:\Users\alice\goal.md",
        r"path:\\fileserver\share\goal.md",
        r"\\?\UNC\fileserver\share\goal.md",
        r"path:\\?\UNC\fileserver\share\goal.md",
        r"\\?\Volume{01234567-89ab-cdef-0123-456789abcdef}\Users\alice\goal.md",
        r"path:\\?\Volume{01234567-89ab-cdef-0123-456789abcdef}\Users\alice\goal.md",
        r"\\?\volume{01234567-89ab-cdef-0123-456789abcdef}\Users\alice\goal.md",
        r"\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy1\Users\alice\secret.txt",
        r"path:\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy1\Users\alice\secret.txt",
    ],
)
def test_windows_local_paths_are_redacted_and_rejected(path: str) -> None:
    redacted = public_safety.redact_public_text(
        f"private source: {path}", limit=200
    )

    assert path not in redacted
    assert "<local-path-redacted>" in redacted
    assert public_safety.scan_public_boundary_text(path) == {
        "ok": False,
        "warnings": ["absolute local path"],
    }


@pytest.mark.parametrize(
    "text",
    [
        "https://example.com/a",
        "12:30/45",
        "3:4/5",
        "relative/path.md",
    ],
)
def test_colon_and_slash_text_without_windows_paths_stays_public(text: str) -> None:
    assert public_safety.redact_public_text(text, limit=200) == text
    assert public_safety.scan_public_boundary_text(text) == {
        "ok": True,
        "warnings": [],
    }


def test_colon_prefixed_unix_paths_keep_the_existing_boundary() -> None:
    path = "source:/Users/alice/goal.md"

    assert "<local-path-redacted>" in public_safety.redact_public_text(
        path, limit=200
    )
    assert public_safety.scan_public_boundary_text(path) == {
        "ok": False,
        "warnings": ["absolute local path"],
    }


@pytest.mark.parametrize(
    "token",
    [
        "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4",
        "github_pat_11ABCDEFG0" + "a1B2c3D4e5F6",
        "AKIA" + "7Q2Z3XJ5V6N8W1PL",
        "ASIA" + "7Q2Z3XJ5V6N8W1PL",
        "xoxb-" + "123456789-abcdef",
        "AIzaSyA" + "1234567890abcdefghij",
        "sk_live_51H8" + "aBcDeFgHiJkL",
        "npm_" + "a1B2c3D4e5F6g7H8i9J0",
        "pypi-AgEIcHlwaS5vcmc" + "AAAAAAAAAA",
        "sk-proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0",
        "sk-svcacct-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0",
        "sk-admin-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0",
        "sk-ant-api03-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0",
        "eyJhbGciOiJIUzI1NiJ9" + ".eyJzdWIiOiIxMjM0NTY3ODkwIn0" + ".SflKxwRJSMeKKF2QT4f",
    ],
)
def test_unlabeled_provider_tokens_fail_the_boundary_scan(token: str) -> None:
    text = f"CI log fragment: pushed with {token} to the registry mirror"

    assert public_safety.scan_public_boundary_text(text) == {
        "ok": False,
        "warnings": ["provider token"],
    }


@pytest.mark.parametrize(
    "text",
    [
        "npm run build && npm test",
        "gh pr list --limit 5",
        "AWS key ids start AKIA and ASIA, then sixteen more characters",
        "pypi- prefix alone is not a token",
        "sk-proj-abcdefghijklmnop is an OpenAI project key shape",
        "sk-svcacct-abcdefghijklmnop is a short example",
        "sk-admin-abcdefghijklmnop is a short example",
        "sk-ant-abcdefghijklmnop is a short example",
        "sk-custom-" + "abcdefghijklmnopqrstuvwx",
    ],
)
def test_ordinary_prose_and_short_provider_lookalikes_stay_public(text: str) -> None:
    assert public_safety.scan_public_boundary_text(text) == {
        "ok": True,
        "warnings": [],
    }


def test_labeled_credential_assignment_keeps_its_own_warning() -> None:
    text = "deploy used access_token=ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"

    result = public_safety.scan_public_boundary_text(text)

    assert result["ok"] is False
    assert result["warnings"] == ["credential assignment", "provider token"]
