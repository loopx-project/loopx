from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_probe(code: str) -> dict[str, object]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_public_safe_text_defers_heavy_regex_compilation_until_accessed() -> None:
    probe = _run_probe(
        """
import json
import loopx.public_safe_text as pst

heavy_names = (
    "SECRET_LIKE_SURFACE_PATTERN",
    "PRESENTATION_PUBLIC_BOUNDARY_PATTERNS",
    "PRESENTATION_LOCAL_PATH_PATTERNS",
    "LOCAL_PATH_SURFACE_PATTERN",
    "PRIVATE_TEXT_PATTERNS",
    "HOST_DIAGNOSTIC_CREDENTIAL_PATTERN",
    "REPORT_CREDENTIAL_PATTERN",
)
eager_on_import = [name for name in heavy_names if name in pst.__dict__]
first = pst.SECRET_LIKE_SURFACE_PATTERN
second = pst.SECRET_LIKE_SURFACE_PATTERN
still_deferred = [name for name in heavy_names if name != "SECRET_LIKE_SURFACE_PATTERN" and name not in pst.__dict__]
print(json.dumps({
    "eager_on_import": eager_on_import,
    "singleton": first is second,
    "still_deferred_count": len(still_deferred),
    "in_dir": all(name in dir(pst) for name in heavy_names),
}))
"""
    )
    assert probe["eager_on_import"] == []
    assert probe["singleton"] is True
    assert probe["still_deferred_count"] == 6
    assert probe["in_dir"] is True


def test_mask_http_url_paths_fast_path_matches_url_free_and_url_bearing_inputs() -> None:
    from loopx.public_safe_text import mask_http_url_paths

    assert mask_http_url_paths("plain text /Users/alice") == "plain text /Users/alice"
    masked = mask_http_url_paths("see https://example.com/home/doc ok")
    assert "https://" not in masked
    assert masked.startswith("see ") and masked.endswith(" ok")
    assert len(masked) == len("see https://example.com/home/doc ok")
    assert mask_http_url_paths("path:/https://example.com/doc") == "path:/https://example.com/doc"
