"""Operation Hosts keep complete work preparation ahead of native initialization."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from loopx.control_plane.turn_driver import codex_operation_host, dsh_operation_host
from loopx.control_plane.turn_driver.host_candidate import complete_host_input
from tests.control_plane.test_turn_host_decision_capture import (
    _pending_goal_contract,
    complete_host_request as complete_host_request,
)


class PreflightObserved(Exception):
    """Stop at the native boundary, before this test starts any provider."""


@pytest.mark.parametrize('wire', [False, True], ids=['executor', 'complete-wire'])
def test_optional_session_metadata_preserves_prompt_and_standalone_scope_checks(complete_host_request, wire):
    from loopx.control_plane.turn_driver.codex_sessions import _lineage
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, render_prompt

    internal, _source = complete_host_request
    request = complete_host_input(internal) if wire else deepcopy(internal)
    original = extract_turn_authority(request)
    prepared = extract_turn_authority(request, include_session_lineage=True)
    assert render_prompt(prepared) == render_prompt(original)
    lineage = prepared.pop('_session_lineage')
    assert prepared == original
    for scope in ['todo', 'agent']:
        assert _lineage(request, session_scope=scope, checked_lineage=lineage) == _lineage(request, session_scope=scope)
    assert lineage == prepared['_work_identity']


def _options(tmp_path, source):
    registry = Path(source['registry'])
    goal = next(g for g in json.loads(registry.read_text())['goals']
                if g.get('id', g.get('goal_id')) == source['goal_id'])
    executable = tmp_path / 'operation-preflight-executable'
    executable.write_text('synthetic file pin; this executable is never started')
    executable.chmod(0o700)
    return dict(runtime_root=Path(source['runtime_root']), registry_path=registry,
                project=Path(goal['repo']), model='test-model', reasoning_effort='xhigh'), executable


@pytest.mark.parametrize('host', ['codex', 'dsh'])
@pytest.mark.parametrize('wire', [False, True], ids=['executor', 'complete-wire'])
@pytest.mark.parametrize('state', ['valid', 'pending_goal', 'damaged_source'])
def test_operation_preflight_uses_one_checked_source_before_native_boundary(
    complete_host_request, tmp_path, monkeypatch, host, wire, state,
):
    from loopx.control_plane.quota import turn_envelope

    original, source = complete_host_request
    request = deepcopy(original)
    if state == 'pending_goal':
        request['work_contract'], request['turn_envelope'] = _pending_goal_contract(source)
    if wire:
        request = complete_host_input(request) if state != 'pending_goal' else {
            **{k: v for k, v in request.items() if k != 'turn_envelope'},
            'schema_version': 'loopx_turn_host_request_v1',
        }
    if state == 'damaged_source':
        request['work_contract']['reason'] = 'changed source before operation preflight'
    before = deepcopy(request)
    options, executable = _options(tmp_path, source)
    calls, native = [], []
    projection = turn_envelope.effect_runtime_projection_result

    def observe(method, arguments, **kwargs):
        if arguments.get('operation') in {'host_dispatch_context', 'complete_host_lineage'}:
            calls.append((arguments['operation'], deepcopy(arguments)))
        return projection(method, arguments, **kwargs)

    def native_boundary(*_args, **_kwargs):
        native.append(True)
        raise PreflightObserved

    monkeypatch.setattr(turn_envelope, 'effect_runtime_projection_result', observe)
    if host == 'codex':
        monkeypatch.setattr(codex_operation_host.CodexChatAgentSession, 'start', native_boundary)

        def run():
            return codex_operation_host.run_codex_operation_host(
                request, **options, codex_bin=str(executable), timeout_seconds=5)
    else:
        from loopx.hosts.dsh import native_operation

        monkeypatch.setitem(
            sys.modules,
            "deepseek_harness",
            SimpleNamespace(DeepSeekHarness=native_boundary, DeepSeekHarnessConfig=native_boundary),
        )
        monkeypatch.setattr(native_operation, "_sdk_runtime_pin", native_boundary)

        def run():
            return dsh_operation_host.run_dsh_operation_host(
                request, **options, dsh_home=tmp_path / 'dsh-home',
                operation_module=executable, provider='fixture-provider', max_tokens=128)

    if state == 'valid':
        with pytest.raises(PreflightObserved):
            run()
        assert native == [True]
        assert [operation for operation, _ in calls] == ['host_dispatch_context']
        assert calls[0][1]['include_session_lineage'] is True
    else:
        with pytest.raises((RuntimeError, ValueError)) as rejected:
            run()
        if state == 'pending_goal':
            assert 'Goal' in str(rejected.value) + str(rejected.value.__cause__)
        else:
            assert any(word in str(rejected.value) for word in ['complete', 'integrity', 'source'])
        assert native == []
    assert request == before
    assert not list(Path(source['runtime_root']).glob('goals/*/turn-sessions/*.json'))


@pytest.mark.parametrize('wire', [False, True], ids=['executor', 'complete-wire'])
def test_codex_operation_rechecks_source_after_native_initialization(
    complete_host_request, tmp_path, monkeypatch, wire,
):
    from tests.test_codex_operation_host import FAKE_SERVER

    internal, source = complete_host_request
    request = complete_host_input(internal) if wire else deepcopy(internal)
    options, executable = _options(tmp_path, source)
    executable.write_text(FAKE_SERVER)
    prompt = tmp_path / 'sent-prompt.txt'
    monkeypatch.setenv('FAKE_OPERATION_PROMPT_FILE', str(prompt))
    start = codex_operation_host.CodexChatAgentSession.start
    sessions = []

    def changed_after_start(**kwargs):
        session = start(**kwargs)
        sessions.append(session.thread_id)
        request['work_contract']['reason'] = 'changed during native initialization'
        return session

    monkeypatch.setattr(codex_operation_host.CodexChatAgentSession, 'start', changed_after_start)
    with pytest.raises((RuntimeError, ValueError), match='complete|integrity|source'):
        codex_operation_host.run_codex_operation_host(
            request, **options, codex_bin=str(executable), timeout_seconds=5)
    assert len(sessions) == 1
    assert not prompt.exists()  # The fresh post-start check precedes turn/start.


def test_dsh_operation_host_rejects_omitted_operation_module_without_oar(
    complete_host_request, tmp_path,
):
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError

    internal, source = complete_host_request
    options, _executable = _options(tmp_path, source)
    with pytest.raises(BuiltInHostError, match="oar_dsh_output_token_limit_unsupported") as exc_info:
        dsh_operation_host.run_dsh_operation_host(
            deepcopy(internal),
            **options,
            dsh_home=tmp_path / 'dsh-home',
            operation_module=None,
            provider='fixture-provider',
            max_tokens=128,
        )
    assert exc_info.value.failure_kind == "contract_rejected"
