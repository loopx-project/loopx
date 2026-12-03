"""Presentation public-boundary checks reject raw credential values (Refs #9424)."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys

import pytest

from loopx.chat import manager_details
from loopx.presentation import public_safety, static_site

NON_BASIC_CREDENTIAL_VALUES = (
    "Author" + "ization: Bear" + "er 8f3a1c9e7b2d4f6a0c5e8b1d3f7a9c2e",
    "pass" + 'word = "correct-horse-battery-staple"',
    "sec" + "ret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "https://deploy:" + "sup3rsec" + "ret@internal.example.com/repo",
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
    "Author" + "ization: Bear" + "er sample",
    '{"Author' + 'ization": "Bear' + 'er sample"}',
    "author" + "ization = Digest abc",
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


@pytest.mark.parametrize("value", BASIC_AUTH_CREDENTIAL_VALUES)
def test_presentation_boundary_rejects_basic_auth_credential_value(value: str) -> None:
    assert public_safety.scan_public_boundary_text(value) == {
        "ok": False,
        "warnings": ["basic-auth credential value"],
    }


def test_manager_detail_text_omits_raw_credential_values() -> None:
    for value in (*NON_BASIC_CREDENTIAL_VALUES, *BASIC_AUTH_CREDENTIAL_VALUES):
        assert manager_details._text(value) == "[sensitive text omitted]"


def test_static_site_scan_rejects_raw_credential_values(tmp_path: Path) -> None:
    asset = tmp_path / "index.html"
    for value in NON_BASIC_CREDENTIAL_VALUES:
        with pytest.raises(static_site.StaticSiteContractError, match="credential value"):
            static_site._scan_public_text(asset, "index.html", f"<p>{value}</p>".encode())
    for value in BASIC_AUTH_CREDENTIAL_VALUES:
        with pytest.raises(
            static_site.StaticSiteContractError, match="basic-auth credential value"
        ):
            static_site._scan_public_text(asset, "index.html", f"<p>{value}</p>".encode())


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
        "read pass" + "word policy from documentation",
    ),
)
def test_ordinary_prose_stays_public_safe(text: str) -> None:
    assert public_safety.scan_public_boundary_text(text) == {
        "ok": True,
        "warnings": [],
    }
