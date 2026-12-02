"""Presentation public-boundary checks reject raw credential values (Refs #9424)."""

from __future__ import annotations

from pathlib import Path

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
)

BASIC_AUTH_CREDENTIAL_VALUE = (
    "Author" + "ization: Bas" + "ic dXNlcjpwYXNzd29yZA=="
)


@pytest.mark.parametrize("value", NON_BASIC_CREDENTIAL_VALUES)
def test_presentation_boundary_rejects_raw_credential_values(value: str) -> None:
    assert public_safety.scan_public_boundary_text(value) == {
        "ok": False,
        "warnings": ["credential value"],
    }


def test_presentation_boundary_rejects_basic_auth_credential_value() -> None:
    assert public_safety.scan_public_boundary_text(BASIC_AUTH_CREDENTIAL_VALUE) == {
        "ok": False,
        "warnings": ["basic-auth credential value"],
    }


def test_manager_detail_text_omits_raw_credential_values() -> None:
    for value in (*NON_BASIC_CREDENTIAL_VALUES, BASIC_AUTH_CREDENTIAL_VALUE):
        assert manager_details._text(value) == "[sensitive text omitted]"


def test_static_site_scan_rejects_raw_credential_values(tmp_path: Path) -> None:
    asset = tmp_path / "index.html"
    bearer_html = f"<p>{NON_BASIC_CREDENTIAL_VALUES[0]}</p>".encode()
    basic_html = f"<p>{BASIC_AUTH_CREDENTIAL_VALUE}</p>".encode()
    with pytest.raises(static_site.StaticSiteContractError, match="credential value"):
        static_site._scan_public_text(asset, "index.html", bearer_html)
    with pytest.raises(
        static_site.StaticSiteContractError, match="basic-auth credential value"
    ):
        static_site._scan_public_text(asset, "index.html", basic_html)


@pytest.mark.parametrize(
    "text",
    (
        "the Bear" + "er tok" + "en expired before the retry",
        "tok" + "en budget left for this stage: 1200",
        "basic control-plane contract check passed",
        "owner authorization was recorded in the audit ledger",
        "https://example.com/docs/public-guide",
        "read pass" + "word policy from documentation",
    ),
)
def test_ordinary_prose_stays_public_safe(text: str) -> None:
    assert public_safety.scan_public_boundary_text(text) == {
        "ok": True,
        "warnings": [],
    }
