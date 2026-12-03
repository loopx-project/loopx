from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx import contract
from loopx.contract import scan_public_boundary


AUTH_HEADER = "Author" + "ization:"
BEARER = "Bear" + "er"
TOKEN_ASSIGN = "tok" + "en="
PASSWORD_ASSIGN = "pass" + "word="
REAL_BEARER_VALUE = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
PRIVATE_LARK_TENANT_HOST = "tenant.lark" + "office.com"
ROOT = Path(__file__).resolve().parents[1]


def _scan_line(tmp_path: Path, line: str) -> dict[str, list[str]]:
    (tmp_path / "sample.md").write_text(f"{line}\n", encoding="utf-8")
    payload = scan_public_boundary([tmp_path])
    return {
        "hits": payload["hits"],
        "credential_reference_hits": payload.get("credential_reference_hits", []),
    }


@pytest.mark.parametrize(
    "line",
    [
        f'curl -H "{AUTH_HEADER} {BEARER} $SERVICE_TOKEN" https://example.test',
        f"{AUTH_HEADER} {BEARER} ${{SERVICE_TOKEN}}",
        f"{PASSWORD_ASSIGN}%SERVICE_SECRET%",
        f'{PASSWORD_ASSIGN}os.environ["SERVICE_SECRET"]',
        f"{TOKEN_ASSIGN}process.env.SERVICE_TOKEN",
        f'{TOKEN_ASSIGN}"$(cat "$BASE/.env")"',
        f"{AUTH_HEADER} {BEARER} <SERVICE_TOKEN>",
        f'{PASSWORD_ASSIGN}"changeme"',
        f"the API takes a {BEARER} token (JWT, 1h expiry)",
        f"{PASSWORD_ASSIGN}service_password, secure=True",
        f"{TOKEN_ASSIGN}config.token)",
        AUTH_HEADER,
        "AK" + "IAIOSFODNN7EXAMPLE",
        f"{AUTH_HEADER} Basic {{encoded}}",
        f'auth = f"Proxy-{AUTH_HEADER} Basic {{encoded}}\\r\\n"',
        f"{AUTH_HEADER} Basic {{config.encoded}}",
        # A template interpolation is a runtime expression even when the
        # expression starts with a call rather than a name.
        f"{TOKEN_ASSIGN}${{(await linkTokens.issue()).token}}",
        f"{{ user{AUTH_HEADER} userAuthLevel, rationale: 'authorized' }}",
    ],
)
def test_non_literal_credential_hits_are_downgraded(tmp_path: Path, line: str) -> None:
    payload = _scan_line(tmp_path, line)

    assert payload["hits"] == []
    assert len(payload["credential_reference_hits"]) == 1


@pytest.mark.parametrize(
    "line",
    [
        f"{AUTH_HEADER} {BEARER} {REAL_BEARER_VALUE}",
        # RFC 6750 token68 values use the base64 alphabet, including `+`, `/`
        # and `=` padding inside the first twenty characters.
        f"{AUTH_HEADER} {BEARER} ab+cdefghijklmnop1234567890==",
        f'curl -H "{AUTH_HEADER} {BEARER} a/b+c/d+e/f+g/h+i/j+k/l==" https://example.test',
        # A bare Bearer value may start with any token68 character.
        f'header = "{BEARER} +AbCdEfGhIjKlMnOpQrStUvWx=="',
        f"{BEARER} /bcdefghijklmnop1234567890==",
        f"{BEARER} ~bcdefghijklmnop1234567890==",
        # Escapes or delimiters after the value do not end the credential.
        f'auth = "{AUTH_HEADER} {BEARER} ab+cdefghijklmnop1234567890==\\r\\n"',
        f'{{"Authorization": "{BEARER} ab+cdefghijklmnop1234567890==\\"}}',
        f"<header>{AUTH_HEADER} {BEARER} ab+cdefghijklmnop1234567890==</header>",
        f"{AUTH_HEADER} {BEARER} ab+cdefghijklmnop1234567890==: expired",
        f"?{AUTH_HEADER} {BEARER} ab+cdefghijklmnop1234567890==&x=1",
        # Twenty characters including padding is a full-length token68.
        f"{AUTH_HEADER} {BEARER} YWJjZGVmZ2hpamtsbQ==",
        f"{AUTH_HEADER} {BEARER} ab+cdefghijklmnopq==",
        f"{AUTH_HEADER} {BEARER} YWJjZGVmZ2hpamtsbW4=",
        f"{TOKEN_ASSIGN}{REAL_BEARER_VALUE}",
        f"{PASSWORD_ASSIGN}hunter2",
        f'{PASSWORD_ASSIGN}"hunter2",',
        "AK" + "IA1234567890ABCDEF",
        f"{AUTH_HEADER} Basic QWxhZGRpbjpvcGVu",
        f"{AUTH_HEADER} Basic {{encoded}}literal",
        f"{AUTH_HEADER} Basic {{encoded}} QWxhZGRpbjpvcGVu",
        f"{AUTH_HEADER} Basic {{encoded + literal}}",
    ],
)
def test_literal_credential_hits_stay_errors(tmp_path: Path, line: str) -> None:
    payload = _scan_line(tmp_path, line)

    assert len(payload["hits"]) == 1
    assert payload["hits"][0].endswith(": credential")
    assert payload["credential_reference_hits"] == []


@pytest.mark.parametrize(
    "line",
    [
        f"<Widget {TOKEN_ASSIGN}{{token}} />",
        f"<Widget {TOKEN_ASSIGN}{{joined.token}} />",
        f"    {TOKEN_ASSIGN}{{token}}",
        f"<Widget {TOKEN_ASSIGN}{{ credentials.current.token }} />",
        f"state.requests.push({{ {AUTH_HEADER.lower()} req.headers.authorization }});",
        f"state.requests.push({{ {AUTH_HEADER.lower()} req.headers.authorization, count: 1 }});",
        f"print(f\"https://example.test/#{TOKEN_ASSIGN}{{link['token']}}\")",
        f"route.startsWith('{TOKEN_ASSIGN}')",
        f"route.indexOf('{TOKEN_ASSIGN}') === 0",
        f"href.includes('{TOKEN_ASSIGN}')",
        f'const header = "{AUTH_HEADER}";',
        f"if (field === '{AUTH_HEADER.lower()}') {{}}",
        f"// An empty `?{TOKEN_ASSIGN}` must not erase a working login.",
        f"test('reads ?{TOKEN_ASSIGN} and scrubs', () => {{}})",
        f"takeLinkToken('https://example.test/?{TOKEN_ASSIGN}')",
        f'takeLinkToken("https://example.test/?{TOKEN_ASSIGN}")',
    ],
)
def test_source_credential_references_are_not_literals(tmp_path: Path, line: str) -> None:
    payload = _scan_line(tmp_path, line)

    assert payload["hits"] == []
    assert payload["credential_reference_hits"] == ["sample.md:1: credential"]


@pytest.mark.parametrize(
    "line",
    [
        f'<Widget {TOKEN_ASSIGN}"abc123def" />',
        f"<Widget {TOKEN_ASSIGN}{{'sk-live-abc123def'}} />",
        f"<Widget {TOKEN_ASSIGN}{{'abc123def'}} />",
        f"<Widget {TOKEN_ASSIGN}{{token + 'abc123def'}} />",
        f"https://example.test/?{TOKEN_ASSIGN}abc123",
        f"takeLinkToken('https://example.test/?{TOKEN_ASSIGN}abc123')",
        f"takeLinkToken('https://example.test/?{TOKEN_ASSIGN}%20abc123')",
        f"{TOKEN_ASSIGN} abc123",
        f"takeLinkToken('https://example.test/?{TOKEN_ASSIGN} abc123')",
        f"takeLinkToken('https://example.test/?{TOKEN_ASSIGN}{{config.token}}')",
        f'<Widget {TOKEN_ASSIGN}"{{token}}" />',
        f"{AUTH_HEADER} abcdefghijk.lmnopqrst",
        f"{AUTH_HEADER} req.headers.authorization",
        f"'{{ {AUTH_HEADER.lower()} req.headers.authorization }}'",
        f"{{ {AUTH_HEADER.lower()} '{BEARER} {REAL_BEARER_VALUE}' }}",
        f"{{ {AUTH_HEADER.lower()} 'req.headers.authorization' }}",
        f"{{ {AUTH_HEADER.lower()} req.headers.authorization + 'abc123def' }}",
        f"{TOKEN_ASSIGN}{{link['token']}}abc123def",
        f"{TOKEN_ASSIGN}{{token}}abc123def",
        # A field spelling and a plausible enum value do not establish its type.
        f"{{ user{AUTH_HEADER} 'high' }}",
        f"{{ user{AUTH_HEADER} 'abc123def' }}",
    ],
)
def test_source_shaped_literals_and_ambiguous_values_stay_blocked(
    tmp_path: Path, line: str,
) -> None:
    payload = _scan_line(tmp_path, line)

    assert payload["hits"] == ["sample.md:1: credential"]
    assert payload["credential_reference_hits"] == []


def test_a_literal_on_a_line_with_references_still_fails(tmp_path: Path) -> None:
    line = f"{PASSWORD_ASSIGN}$SERVICE_SECRET {TOKEN_ASSIGN}{REAL_BEARER_VALUE}"

    payload = _scan_line(tmp_path, line)

    assert len(payload["hits"]) == 1
    assert payload["credential_reference_hits"] == []


def test_blocked_private_doc_url_does_not_probe_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "private-link.md").write_text(
        "https://docs." + "internal/example\n",
        encoding="utf-8",
    )

    def fail_git_probe(_: Path) -> dict[str, object]:
        pytest.fail("blocked private document URLs do not need git classification")

    monkeypatch.setattr(contract, "_git_probe", fail_git_probe)

    payload = scan_public_boundary([tmp_path])

    assert payload["ok"] is False
    assert payload["hits"] == ["private-link.md:1: private_doc_url"]


def test_public_lark_developer_console_is_not_a_private_doc_url(tmp_path: Path) -> None:
    payload = _scan_line(
        tmp_path,
        "https://open.larkoffice.com/page/scope-apply?clientID=<app_id>",
    )

    assert payload["hits"] == []


@pytest.mark.parametrize(
    "line",
    [
        f"https://{PRIVATE_LARK_TENANT_HOST}/wiki/example",
        (
            "https://open.larkoffice.com/page/scope-apply "
            f"https://{PRIVATE_LARK_TENANT_HOST}/wiki/example"
        ),
    ],
)
def test_private_lark_tenant_urls_remain_blocked(tmp_path: Path, line: str) -> None:
    payload = _scan_line(tmp_path, line)

    assert len(payload["hits"]) == 1
    assert payload["hits"][0].endswith(": private_doc_url")


# A provider token carries its issuer in the prefix, so no label says what it
# is. The shapes come from the canonical public-safety owner instead of a
# second list here: this rule gates repository publication, and a list that
# recognized only some issuers certified the rest as public-safe.
PROVIDER_TOKEN_SAMPLES = [
    "sk-proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0",
    "sk-svcacct-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0",
    "sk-admin-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0",
    "sk-ant-api03-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0",
    "ghp_" + "16C7e42F292c6912E7710c838347Ae178B4a",
    "github_pat_" + "11ABCDEFG0123456789_abcdefghijklmnopqrstuvwxyz0123456789",
    "xoxb-" + "123456789012-abcdefghijkl",
    "sk_live_" + "abcdefghijklmnopqrst",
    "npm_" + "abcdefghijklmnopqrstuvwxyz",
    "pypi-" + "abcdefghijklmnopqrst",
    "AIza" + "SyD-1234567890abcdefghijklmnopqrstu",
    "eyJ" + "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.dozjgNryP4J3jVmNHl0w5N_XgL0n3",
]


@pytest.mark.parametrize("token", PROVIDER_TOKEN_SAMPLES)
def test_unlabeled_provider_tokens_are_credential_errors(
    tmp_path: Path,
    token: str,
) -> None:
    payload = _scan_line(tmp_path, f"token {token}")

    assert len(payload["hits"]) == 1
    assert payload["hits"][0].endswith(": credential")
    assert payload["credential_reference_hits"] == []


def test_credential_rule_reuses_the_canonical_provider_shape_owner() -> None:
    from loopx.public_safe_text import PROVIDER_TOKEN_SHAPE_PATTERN_SOURCE

    assert (
        PROVIDER_TOKEN_SHAPE_PATTERN_SOURCE
        in contract.LEAK_RULES["credential"].pattern.pattern
    )


def test_a_short_provider_lookalike_stays_clean(tmp_path: Path) -> None:
    payload = _scan_line(tmp_path, "token gh_preview, not a credential")

    assert payload["hits"] == []
    assert payload["credential_reference_hits"] == []


PROVIDER_TOKENS_WITH_PLACEHOLDER_BODY = [
    "ghp_" + "dummy" + "1234567890abcdefghijklmnop",
    "npm_" + "example" + "1234567890abcdefghij",
    "sk-proj-" + "example" + "1234567890abcdefghij",
    "sk-svcacct-" + "example" + "1234567890abcdefghij",
    "sk-admin-" + "example" + "1234567890abcdefghij",
    "sk-ant-api03-" + "example" + "1234567890abcdefghij",
]


@pytest.mark.parametrize("token", PROVIDER_TOKENS_WITH_PLACEHOLDER_BODY)
def test_provider_placeholder_words_inside_the_body_stay_literal_errors(
    tmp_path: Path,
    token: str,
) -> None:
    payload = _scan_line(tmp_path, f"token {token}")

    assert payload["hits"] == ["sample.md:1: credential"]
    assert payload["credential_reference_hits"] == []


def _run_check_cli(tmp_path: Path, line: str) -> tuple[int, dict[str, object]]:
    outgoing = tmp_path / "outgoing.md"
    outgoing.write_text(f"{line}\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(tmp_path / "registry.json"),
            "--runtime-root",
            str(tmp_path / "runtime"),
            "check",
            "--scan-path",
            str(outgoing),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        check=False,
    )
    assert result.stdout, result.stderr
    return result.returncode, json.loads(result.stdout)


@pytest.mark.parametrize("token", PROVIDER_TOKENS_WITH_PLACEHOLDER_BODY)
def test_real_check_cli_rejects_provider_placeholder_words_inside_the_body(
    tmp_path: Path,
    token: str,
) -> None:
    returncode, payload = _run_check_cli(tmp_path, f"token {token}")

    assert returncode == 1
    assert payload["ok"] is False
    assert payload["public_boundary_scan"]["ok"] is False
    assert any(
        row["code"] == "public_boundary_violation"
        for row in payload["error_diagnostics"]
    )


@pytest.mark.parametrize("token", PROVIDER_TOKEN_SAMPLES)
@pytest.mark.parametrize(
    "template",
    [
        '<Widget ' + TOKEN_ASSIGN + '"%s" />',
        '<Widget ' + TOKEN_ASSIGN + "{'%s'} />",
        "https://example.test/?" + TOKEN_ASSIGN + "%s",
        "{ " + AUTH_HEADER.lower() + " '" + BEARER + " %s' }",
        AUTH_HEADER + " " + BEARER + " %s",
        # Every match still matters; a source reference cannot clear a literal.
        '<Widget ' + TOKEN_ASSIGN + '{token} /> ' + AUTH_HEADER + ' ' + BEARER + ' %s',
    ],
)
def test_provider_literals_block_even_beside_source_references(
    tmp_path: Path, token: str, template: str,
) -> None:
    payload = _scan_line(tmp_path, template % token)

    assert payload["hits"] == ["sample.md:1: credential"]
    assert payload["credential_reference_hits"] == []
