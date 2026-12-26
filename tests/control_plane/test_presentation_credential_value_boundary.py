"""Presentation public-boundary checks reject raw credential values (Refs #9424)."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from loopx import dash_server
from loopx.chat import manager_details
from loopx.presentation import public_safety, static_site

NON_BASIC_CREDENTIAL_VALUES = (
    "Author" + "ization: Bear" + "er 8f3a1c9e7b2d4f6a0c5e8b1d3f7a9c2e",
    "pass" + 'word = "correct-horse-battery-staple"',
    "sec" + "ret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "sec" + "ret-access-key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "https://deploy:" + "sup3rsec" + "ret@internal.example.com/repo",
    "http://deploy:" + "sample123" + "@internal.example.com/repo",
    "ssh://deploy:" + "sample123" + "@internal.example.com/repo",
    "git+https://deploy:" + "sample123" + "@internal.example.com/repo",
    "postgres://deploy:" + "sample123" + "@internal.example.com/app",
    "-https://deploy:" + "sample123" + "@internal.example.com/repo",
    "123-https://deploy:" + "sample123" + "@internal.example.com/repo",
    "_prefix-https://deploy:" + "sample123" + "@internal.example.com/repo",
    "custom+very-long-scheme-over-thirty-two-characters.v2://deploy:"
    + "sample123"
    + "@internal.example.com/repo",
    ("x" + "a" * 63) + "://deploy:" + "sample123" + "@internal.example.com/repo",
    "refresh_" + "tok" + "en=abcdefghijklmnop",
    "tok" + "en=abcdefghijklmnop",
    "pass" + "word is hunter2hunter2",
    "client sec" + 'ret is "abcd1234"',
    "pass" + "word=hunter2",
    "tok" + "en=abc123",
    "sec" + "ret: hunter2",
    '{"pass' + 'word": "hunter2"}',
    '{"tok' + 'en": "abc123"}',
    '{"sec' + 'ret": "abcd1234"}',
    "access" + "_key=live-val-1234567890",
    json.dumps({"access" + "_key": "live-val-1234567890"}),
    json.dumps({"aws_access" + "_key": "live-val-1234567890"}),
    "Author" + "ization: Bear" + "er sample",
    '{"Author' + 'ization": "Bear' + 'er sample"}',
    "author" + "ization = Digest abc",
)

JSON_CREDENTIAL_ASSIGNMENT_VALUES = (
    json.dumps({"api" + "_key": "live-val-1234567890"}),
    json.dumps({"access" + "_token": "live-val-1234567890"}),
    json.dumps({"auth" + "_token": "live-val-1234567890"}),
    "{'api" + "_key': 'live-val-1234567890'}",
)

BASIC_AUTH_CREDENTIAL_VALUES = (
    "Author" + "ization: Bas" + "ic dXNlcjpwYXNzd29yZA==",
    "Author" + "ization: Bas" + "ic dTpw",
    "Author" + "ization: Bas" + "ic dXNlcjpwYXNz",
    '{"Author' + 'ization": "Bas' + 'ic dTpw"}',
    "author" + "ization = bAs" + "Ic dTpw",
)


@pytest.mark.parametrize("value", NON_BASIC_CREDENTIAL_VALUES)
def test_presentation_boundary_rejects_raw_credential_values(value: str) -> None:
    assert public_safety.scan_public_boundary_text(value) == {
        "ok": False,
        "warnings": ["credential value"],
    }


@pytest.mark.parametrize("value", JSON_CREDENTIAL_ASSIGNMENT_VALUES)
def test_presentation_boundary_rejects_quoted_credential_assignments(
    value: str,
) -> None:
    assert public_safety.scan_public_boundary_text(value) == {
        "ok": False,
        "warnings": ["credential assignment"],
    }


@pytest.mark.parametrize("value", BASIC_AUTH_CREDENTIAL_VALUES)
def test_presentation_boundary_rejects_basic_auth_credential_value(value: str) -> None:
    assert public_safety.scan_public_boundary_text(value) == {
        "ok": False,
        "warnings": ["basic-auth credential value"],
    }


def test_manager_detail_text_omits_raw_credential_values() -> None:
    for value in (
        *NON_BASIC_CREDENTIAL_VALUES,
        *JSON_CREDENTIAL_ASSIGNMENT_VALUES,
        *BASIC_AUTH_CREDENTIAL_VALUES,
    ):
        assert manager_details._text(value) == "[sensitive text omitted]"


def test_static_site_scan_rejects_raw_credential_values(tmp_path: Path) -> None:
    asset = tmp_path / "index.html"
    for value in NON_BASIC_CREDENTIAL_VALUES:
        with pytest.raises(static_site.StaticSiteContractError, match="credential value"):
            static_site._scan_public_text(asset, "index.html", f"<p>{value}</p>".encode())
    for value in JSON_CREDENTIAL_ASSIGNMENT_VALUES:
        with pytest.raises(
            static_site.StaticSiteContractError, match="credential assignment"
        ):
            static_site._scan_public_text(
                tmp_path / "payload.json", "payload.json", value.encode()
            )
    for value in BASIC_AUTH_CREDENTIAL_VALUES:
        with pytest.raises(
            static_site.StaticSiteContractError, match="basic-auth credential value"
        ):
            static_site._scan_public_text(asset, "index.html", f"<p>{value}</p>".encode())


@pytest.mark.parametrize(
    ("key", "expected_warning"),
    (
        ("api" + "_key", "credential assignment"),
        ("access" + "_token", "credential assignment"),
        ("auth" + "_token", "credential assignment"),
        ("access" + "_key", "credential value"),
    ),
)
def test_dash_server_json_boundary_withholds_quoted_credential_keys(
    key: str, expected_warning: str
) -> None:
    responses: list[tuple[int, dict[str, Any]]] = []

    class _Recorder(dash_server.DashRequestHandler):
        def __init__(self) -> None:
            pass

        def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
            responses.append((status, payload))

    _Recorder()._serve_json_with_boundary(
        {key: "live-val-1234567890"}, endpoint="/api/status"
    )
    assert len(responses) == 1
    status, payload = responses[0]
    assert status == 500
    assert payload["ok"] is False
    assert payload["warnings"] == [expected_warning]


def test_long_whitespace_connector_scan_remains_bounded() -> None:
    # Static-site text has no size exemption. A modest padded paragraph must
    # finish without quadratic connector backtracking; use a child deadline
    # so a regression cannot hang the whole test suite.
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; "
            "from loopx.presentation import static_site; "
            "text = ('<p>pass' + 'word' + ' ' * 50000 + '</p>').encode(); "
            "static_site._scan_public_text(Path('index.html'), 'index.html', text)",
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )


def test_long_url_scheme_separator_runs_remain_bounded() -> None:
    # Long CSS/text runs of hyphen, dot, or plus separators must not trigger
    # quadratic scheme-prefix backtracking in the URL userinfo rule.
    subprocess.run(
        [
            sys.executable,
            "-c",
            "\n".join(
                (
                    "import time",
                    "from pathlib import Path",
                    "from loopx.presentation import static_site",
                    "for label, payload in (",
                    "    ('a-', ('/* ' + 'a-' * 50000 + ' */').encode()),",
                    "    ('a.', ('/* ' + 'a.' * 50000 + ' */').encode()),",
                    "    ('a+', ('/* ' + 'a+' * 50000 + ' */').encode()),",
                    "    ('1-', ('/* ' + '1-' * 50000 + ' */').encode()),",
                    "    ('1-a-', ('/* ' + '1-a-' * 25000 + ' */').encode()),",
                    "    ('---', ('/* ' + '-' * 100000 + ' */').encode()),",
                    "    ('_a-', ('/* _' + 'a-' * 50000 + ' */').encode()),",
                    "):",
                    "    t0 = time.perf_counter()",
                    "    static_site._scan_public_text(Path('style.css'), 'style.css', payload)",
                    "    elapsed = time.perf_counter() - t0",
                    "    assert elapsed < 1.0, f'{label} took {elapsed:.3f}s'",
                )
            ),
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )


@pytest.mark.parametrize(
    "text",
    (
        "the Bear" + "er tok" + "en expired before the retry",
        "tok" + "en budget left for this stage: 1200",
        "basic control-plane contract check passed",
        "owner authorization was recorded in the audit ledger",
        "the authorization policy: ask the owner before changing access",
        "Basic authentication requires owner-provided credentials",
        "https://example.com/docs/public-guide",
        "custom+very-long-scheme-over-thirty-two-characters.v2://example.com/docs/public-guide",
        "_https://deploy:sample123@internal.example.com/repo",
        "123https://deploy:sample123@internal.example.com/repo",
        "123-456://deploy:sample123@internal.example.com/repo",
        "read pass" + "word policy from documentation",
        'the "api' + '_key" field stays unset in public exports',
        "read access" + "_key from the operator environment",
        "access" + "_token rotation policy is documented publicly",
        "auth" + "_token expiry triggers a normal refresh",
    ),
)
def test_ordinary_prose_stays_public_safe(text: str) -> None:
    assert public_safety.scan_public_boundary_text(text) == {
        "ok": True,
        "warnings": [],
    }
