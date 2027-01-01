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


def test_reexporter_modules_preserve_lazy_regex_compilation() -> None:
    probe = _run_probe(
        """
import json
import loopx.authority as authority
import loopx.boundary_authority as boundary_authority
import loopx.capabilities.periodic_report.core as pr_core
import loopx.capabilities.periodic_report.field_shapes as pr_field_shapes
import loopx.control_plane.runtime.public_safety as public_safety
import loopx.feedback as feedback
import loopx.public_safe_text as pst

heavy_names = (
    "SECRET_LIKE_SURFACE_PATTERN",
    "PRESENTATION_PUBLIC_BOUNDARY_PATTERNS",
    "PRESENTATION_LOCAL_PATH_PATTERNS",
    "LOCAL_PATH_SURFACE_PATTERN",
    "PRIVATE_TEXT_PATTERNS",
)
eager_after_reexporters = [name for name in heavy_names if name in pst.__dict__]
cold_dir_ok = (
    "PRIVATE_TEXT_PATTERNS" in dir(authority)
    and "PRIVATE_TEXT_PATTERNS" in dir(boundary_authority)
)
identity_ok = (
    authority.PRIVATE_TEXT_PATTERNS is pst.PRIVATE_TEXT_PATTERNS
    and feedback.PRIVATE_TEXT_PATTERNS is pst.PRIVATE_TEXT_PATTERNS
    and boundary_authority.PRIVATE_TEXT_PATTERNS is pst.PRIVATE_TEXT_PATTERNS
    and public_safety.SECRET_LIKE_SURFACE_PATTERN is pst.SECRET_LIKE_SURFACE_PATTERN
)
print(json.dumps({
    "eager_after_reexporters": eager_after_reexporters,
    "cold_dir_ok": cold_dir_ok,
    "identity_ok": identity_ok,
    "loaded_core": bool(pr_core and pr_field_shapes),
}))
"""
    )
    assert probe["eager_after_reexporters"] == []
    assert probe["cold_dir_ok"] is True
    assert probe["identity_ok"] is True
    assert probe["loaded_core"] is True


def test_concurrent_first_access_publishes_one_pattern_tuple() -> None:
    probe = _run_probe(
        """
import json
import sys
import threading

sys.setswitchinterval(0.000001)
import loopx.authority as authority
import loopx.boundary_authority as boundary_authority
import loopx.public_safe_text as pst

modules = (pst, authority, boundary_authority, pst)
barrier = threading.Barrier(len(modules))
values = [None] * len(modules)

def read_patterns(index):
    barrier.wait()
    values[index] = modules[index].PRIVATE_TEXT_PATTERNS

threads = [
    threading.Thread(target=read_patterns, args=(index,))
    for index in range(len(modules))
]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
print(json.dumps({
    "same_object": all(value is values[0] for value in values),
    "all_loaded": all(value is not None for value in values),
}))
"""
    )
    assert probe["same_object"] is True
    assert probe["all_loaded"] is True


def test_mask_http_url_paths_fast_path_matches_url_free_and_url_bearing_inputs() -> None:
    from loopx.public_safe_text import mask_http_url_paths

    assert mask_http_url_paths("plain text /Users/alice") == "plain text /Users/alice"
    masked = mask_http_url_paths("see https://example.com/home/doc ok")
    assert "https://" not in masked
    assert masked.startswith("see ") and masked.endswith(" ok")
    assert len(masked) == len("see https://example.com/home/doc ok")
    assert mask_http_url_paths("path:/https://example.com/doc") == "path:/https://example.com/doc"
