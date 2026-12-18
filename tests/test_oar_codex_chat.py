"""Exhaustive 18-flag security-shell isolation and engine-toggle matrix for OAR Codex Chat."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from loopx.chat.oar_codex_chat import (
    OAR_CODEX_CHAT_ENV,
    CodexChatSecurityShellRequirements,
    is_ordinary_oar_codex_chat_eligible,
    select_codex_chat_backend,
)
from loopx.hosts.oar_client import (
    OAR_EXECUTION_ENGINE_ENV,
    OAR_LEGACY_ENGINE_REMOVED_CODE,
    OarHostError,
)


class _DummyOarClient:
    """Minimal sentinel client ensuring even an injected client cannot bypass the security shell."""


def _base_isolation_cases(tmp_path: Path) -> list[tuple[str, str, dict[str, Any]]]:
    """All 18 high-isolation flags that MUST force direct codex app-server security shell."""
    return [
        ("worker_identity", "worker_identity_setpriv", {"worker_identity": object()}),
        ("permissions_profile", "permissions_profile", {"permissions_profile": "workspace_only"}),
        ("dynamic_tools", "dynamic_tools", {"dynamic_tools": [{"name": "read_context"}]}),
        ("api_transport", "codex_auth_transport", {"api_transport": object()}),
        ("retain_transport", "codex_auth_transport", {"retain_transport": True}),
        ("provider_override", "provider_override", {"provider_override": "custom-provider"}),
        ("read_only_review", "review_mode", {"read_only_review": True}),
        (
            "metadata_review_context",
            "review_mode",
            {"metadata_review_context": {"workspace_path": str(tmp_path)}},
        ),
        (
            "answer_review_context",
            "review_mode",
            {"answer_review_context": {"workspace_path": str(tmp_path)}},
        ),
        ("owner_git_write", "owner_git_write", {"owner_git_write": True}),
        ("custom_codex_home", "custom_codex_home", {"codex_home": tmp_path / "custom-home"}),
        (
            "custom_codex_home_differs_from_implicit",
            "custom_codex_home",
            {
                "codex_home": tmp_path / "custom-home",
                "implicit_codex_home": tmp_path / "implicit-home",
            },
        ),
        (
            "compatibility_catalog_path",
            "compatibility_catalog",
            {"compatibility_catalog_path": tmp_path / "catalog.json"},
        ),
        ("fork_thread_id", "fork_thread", {"fork_thread_id": "thread-fork-1"}),
        ("host_config", "host_config", {"host_config": {"service_tier": "fast"}}),
        ("execution_mode", "execution_mode", {"execution_mode": True}),
        ("has_history_import", "history_import", {"has_history_import": True}),
        (
            "requires_native_turn_options",
            "native_turn_options",
            {"requires_native_turn_options": True},
        ),
        (
            "sandbox_danger_full_access",
            "unsupported_sandbox",
            {"selected_sandbox": "danger-full-access"},
        ),
        ("sandbox_empty", "unsupported_sandbox", {"selected_sandbox": ""}),
        ("sandbox_uppercase", "unsupported_sandbox", {"selected_sandbox": "READ-ONLY"}),
        ("sandbox_padded", "unsupported_sandbox", {"selected_sandbox": "read-only "}),
    ]


@pytest.mark.parametrize(
    ("opt_in_env", "pass_client", "pass_scripted"),
    [
        ("1", False, False),
        ("0", True, False),
        ("0", False, True),
        ("1", True, True),
    ],
    ids=[
        "env_opt_in_only",
        "injected_oar_client_only",
        "injected_scripted_turns_only",
        "env_plus_client_plus_scripted",
    ],
)
def test_all_18_security_shell_flags_never_bypass_to_oar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    opt_in_env: str,
    pass_client: bool,
    pass_scripted: bool,
) -> None:
    monkeypatch.setenv(OAR_CODEX_CHAT_ENV, opt_in_env)
    monkeypatch.delenv(OAR_EXECUTION_ENGINE_ENV, raising=False)
    # Even if binary probing would return True, security-shell checks MUST win before probing.
    monkeypatch.setattr(
        "loopx.chat.oar_codex_chat._codex_binary_supports_oar",
        lambda *_args, **_kwargs: True,
    )
    client: Any = _DummyOarClient() if pass_client else None
    scripted = [{"text": "must-never-run"}] if pass_scripted else None

    for case_name, expected_reason, overrides in _base_isolation_cases(tmp_path):
        kwargs = dict(overrides)
        selected_sandbox = str(kwargs.pop("selected_sandbox", "read-only"))
        req = CodexChatSecurityShellRequirements(selected_sandbox=selected_sandbox, **kwargs)
        route = select_codex_chat_backend(
            req,
            resolved_binary="/usr/bin/codex",
            oar_client=client,
            oar_scripted_turns=scripted,
        )
        assert route.backend == "direct_app_server", case_name
        assert route.uses_oar is False, case_name
        assert route.requires_security_shell is True, case_name
        assert expected_reason in route.reasons, (case_name, expected_reason, route.reasons)

        eligible = is_ordinary_oar_codex_chat_eligible(
            resolved_binary="/usr/bin/codex",
            selected_sandbox=selected_sandbox,
            permissions_profile=req.permissions_profile,
            worker_identity=req.worker_identity,
            dynamic_tools=req.dynamic_tools,
            api_transport=req.api_transport,
            retain_transport=req.retain_transport,
            provider_override=req.provider_override,
            read_only_review=req.read_only_review,
            metadata_review_context=req.metadata_review_context,
            answer_review_context=req.answer_review_context,
            owner_git_write=req.owner_git_write,
            codex_home=req.codex_home,
            implicit_codex_home=req.implicit_codex_home,
            compatibility_catalog_path=req.compatibility_catalog_path,
            fork_thread_id=req.fork_thread_id,
            account_runtime_root=tmp_path / "accounts",
            host_config=req.host_config,
            execution_mode=req.execution_mode,
            has_history_import=req.has_history_import,
            requires_native_turn_options=req.requires_native_turn_options,
            oar_client=client,
            oar_scripted_turns=scripted,
        )
        assert eligible is False, case_name


def test_combined_security_shell_flags_report_every_active_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(OAR_CODEX_CHAT_ENV, "1")
    req = CodexChatSecurityShellRequirements(
        selected_sandbox="danger-full-access",
        permissions_profile="workspace_only",
        worker_identity=object(),
        owner_git_write=True,
        codex_home=tmp_path / "custom",
        api_transport=object(),
        provider_override="custom",
        compatibility_catalog_path=tmp_path / "cat.json",
        host_config={"k": "v"},
        dynamic_tools=[{"name": "t"}],
        read_only_review=True,
        fork_thread_id="t-1",
        execution_mode=True,
        has_history_import=True,
        requires_native_turn_options=True,
    )
    route = select_codex_chat_backend(
        req,
        resolved_binary="/usr/bin/codex",
        oar_client=_DummyOarClient(),  # type: ignore[arg-type]
        oar_scripted_turns=[{"text": "never"}],
    )
    assert route.uses_oar is False
    assert route.requires_security_shell is True
    assert set(route.reasons) == {
        "unsupported_sandbox",
        "permissions_profile",
        "worker_identity_setpriv",
        "owner_git_write",
        "custom_codex_home",
        "codex_auth_transport",
        "provider_override",
        "compatibility_catalog",
        "host_config",
        "dynamic_tools",
        "review_mode",
        "fork_thread",
        "execution_mode",
        "history_import",
        "native_turn_options",
    }


@pytest.mark.parametrize("sandbox", ["read-only", "workspace-write"])
def test_ordinary_codex_chat_routes_to_oar_when_clean_and_opted_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sandbox: str,
) -> None:
    monkeypatch.setenv(OAR_CODEX_CHAT_ENV, "1")
    monkeypatch.delenv(OAR_EXECUTION_ENGINE_ENV, raising=False)
    monkeypatch.setattr(
        "loopx.chat.oar_codex_chat._codex_binary_supports_oar",
        lambda *_args, **_kwargs: True,
    )
    implicit = tmp_path / "implicit-home"
    req = CodexChatSecurityShellRequirements(
        selected_sandbox=sandbox,
        codex_home=implicit,
        implicit_codex_home=implicit,
    )
    route = select_codex_chat_backend(req, resolved_binary="/usr/bin/codex")
    assert route.backend == "oar"
    assert route.uses_oar is True
    assert route.requires_security_shell is False
    assert route.reasons == ()


@pytest.mark.parametrize("bad_engine", ["legacy", "LEGACY", " legacy ", "unknown"])
@pytest.mark.parametrize("via_runtime_env", [False, True])
def test_oar_codex_chat_rejects_retired_or_unknown_engine_in_process_and_runtime_env(
    monkeypatch: pytest.MonkeyPatch,
    bad_engine: str,
    via_runtime_env: bool,
) -> None:
    monkeypatch.setenv(OAR_CODEX_CHAT_ENV, "1")
    if via_runtime_env:
        monkeypatch.delenv(OAR_EXECUTION_ENGINE_ENV, raising=False)
        runtime_env = {OAR_EXECUTION_ENGINE_ENV: bad_engine}
    else:
        monkeypatch.setenv(OAR_EXECUTION_ENGINE_ENV, bad_engine)
        runtime_env = None

    req = CodexChatSecurityShellRequirements(selected_sandbox="read-only")
    with pytest.raises(OarHostError) as caught:
        select_codex_chat_backend(
            req,
            resolved_binary="/usr/bin/codex",
            runtime_env=runtime_env,
        )
    assert caught.value.code == OAR_LEGACY_ENGINE_REMOVED_CODE
    assert caught.value.failure_kind == "contract_rejected"


def test_oar_codex_chat_short_write_attachment_loop_and_interrupt_edge_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import base64
    import os
    from types import SimpleNamespace

    from loopx.chat import oar_codex_chat

    # 1. Partial os.write() calls must loop until the entire image attachment is written.
    raw_img = b"\x89PNG\r\n\x1a\n" + (b"ABCD1234" * 64)
    data_url = "data:image/png;base64," + base64.b64encode(raw_img).decode("ascii")
    real_write = os.write
    writes: list[int] = []

    def _short_write(fd: int, data: bytes | memoryview) -> int:
        chunk = bytes(data[:17])
        n = real_write(fd, chunk)
        writes.append(n)
        return n

    monkeypatch.setattr(oar_codex_chat.os, "write", _short_write)
    from loopx.chat.attachments import materialize_oar_attachments

    text_blocks, images = materialize_oar_attachments(
        [{"name": "shot.png", "mime_type": "image/png", "data_url": data_url}],
        tmp_path,
    )
    assert text_blocks == []
    assert len(images) == 1
    assert len(writes) > 5, "simulated short writes should require multiple os.write calls"
    assert Path(images[0]["path"]).read_bytes() == raw_img

    # 2. interrupt_oar_codex_chat handles None client/session_key, oar_turn_mismatch, and oar_session_not_found cleanly.
    no_key_session = SimpleNamespace(
        current_turn_id="turn-1",
        _oar_client=None,
        _oar_session_key=None,
        response_timeout_sec=5.0,
        _runtime_error=RuntimeError,
    )
    oar_codex_chat.interrupt_oar_codex_chat(no_key_session, "turn-1")

    class _EndedClient:
        def __init__(self, err_code: str, log: list[float | None]) -> None:
            self._err_code = err_code
            self._log = log

        def abort(
            self, _key: str, *, expected_turn_id: str | None = None, timeout: float | None = None,
        ) -> dict[str, object]:
            del expected_turn_id
            self._log.append(timeout)
            raise OarHostError(self._err_code, f"simulated {self._err_code}")

    for code in ("oar_turn_mismatch", "oar_session_not_found"):
        seen_timeouts: list[float | None] = []
        sess = SimpleNamespace(
            current_turn_id="turn-2",
            _oar_client=_EndedClient(code, seen_timeouts),
            _oar_session_key="sess-1",
            response_timeout_sec=2.0,
            _runtime_error=RuntimeError,
        )
        oar_codex_chat.interrupt_oar_codex_chat(sess, "turn-2")
        assert len(seen_timeouts) == 1
        assert seen_timeouts[0] is not None and 0.25 <= seen_timeouts[0] <= 2.0
