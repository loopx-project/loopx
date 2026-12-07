"""Guard the producer/owner distinction using independent finite counterexamples."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
import time

import pytest

from loopx.semantics import python_production
from loopx.semantics.production import collect_production, validate_production, quota_action_domain
from loopx.semantics.python_production import Production
from loopx.semantics.inventory import SourceFile

ROOT = Path(__file__).resolve().parents[2]
SITE = 'loopx/control_plane/quota/probe.py::emit'


@pytest.mark.parametrize('text', [
    "action = 'run'", "packet.action = 'run'", "dict(action='run')",
    r"packet['\x61ction'] = 'run'", "𝖆ction = 'run'",
    "packet.get('action') == 'run'",
])
def test_literal_scan_keeps_parsed_names_keys_and_keyword_arguments(text):
    source = SourceFile('loopx/literal_probe.py', '.py', text)
    assert python_production.python_literal_uses(source, 'action') == {'run'}


def test_literal_scan_rejects_invalid_syntax_without_a_field_mention():
    source = SourceFile('loopx/broken_probe.py', '.py', 'def broken(')
    with pytest.raises(SyntaxError):
        python_production.python_literal_uses(source, 'action')
    with pytest.raises(SyntaxError):
        python_production.scan_python_production(source, field='action', enums={})


@pytest.mark.parametrize('text,options,expected', [
    ("def choose():\n return 'run'", {'return_functions': frozenset({'choose'})},
     {('return', frozenset({'run'}), False)}),
    ("class Action:\n RUN='run'\ndef choose():\n return Action.RUN",
     {'enums': {'loopx/field_absence.py::Action': {'RUN': 'run'}}},
     {('enum_result', frozenset({'run'}), False)}),
    ("def pack(result):\n return result\npack('run')",
     {'call_arguments': {'loopx/field_absence.py::pack': {'result': 0}}},
     {('call_argument', frozenset({'run'}), False)}),
    ("def choose(value):\n return value", {'return_functions': frozenset({'choose'})},
     {('return', frozenset(), True)}),
])
def test_field_absence_preserves_registered_and_enum_evidence(text, options, expected):
    source = SourceFile('loopx/field_absence.py', '.py', text)
    assert 'action' not in text
    rows = python_production.scan_python_production(source, **{'field': 'action', 'enums': {}, **options})
    assert {(row.form, row.values, row.unresolved) for row in rows} == expected


def test_field_presence_tracks_source_changes_despite_hash_collisions():
    class CollidingText(str):
        def __hash__(self):
            return 0

    for text, expected in [
        ("other = 'wait'", set()),
        (r"packet['\x61ction'] = 'run'", {'run'}),
        ("other = 'run'", set()),
    ]:
        source = SourceFile('loopx/field_presence.py', '.py', CollidingText(text))
        assert python_production.python_literal_uses(source, 'action') == expected


@pytest.mark.parametrize('first_text,second_text', [
    ("action = 'run'", "action = 'wait'"),
    ("def choose(): return 'run'\naction = choose()",
     "def choose(): return 'wait'\naction = choose()"),
])
def test_shared_parse_keeps_distinct_source_text_despite_hash_collisions(first_text, second_text):
    class CollidingText(str):
        def __hash__(self):
            return 0

    first = SourceFile('loopx/collision_probe.py', '.py', CollidingText(first_text))
    second = SourceFile(first.path, first.suffix, CollidingText(second_text))
    assert python_production.python_literal_uses(first, 'action') == {'run'}
    assert python_production.python_literal_uses(second, 'action') == {'wait'}


def test_literal_queries_preserve_the_shared_parse_tree():
    source = SourceFile('loopx/reused_probe.py', '.py', "action = 'run'\nother = 'wait'")
    tree = python_production._parsed(source)
    before = ast.dump(tree, include_attributes=True)
    assert python_production.python_literal_uses(source, 'action') == {'run'}
    assert python_production.python_literal_uses(source, 'other') == {'wait'}
    assert ast.dump(tree, include_attributes=True) == before


def test_composed_field_does_not_widen_canonical_return_or_establish_owner_liveness():
    v = vocabulary()
    field_domain = {'run', 'wait', 'frontier_wait'}
    normal = Production(SITE, 1, 'dict', frozenset({'run', 'wait'}), False)
    frontier = Production(SITE, 2, 'dict', frozenset({'frontier_wait'}), False)
    assert validate_production('action', v, [normal, frontier], field_domain=field_domain) == []
    with pytest.raises(ValueError, match='no observed producer'):
        validate_production('action', v, [frontier], field_domain=field_domain)
    returned = Production(SITE, 3, 'return', frozenset({'frontier_wait'}), False)
    with pytest.raises(ValueError, match='unregistered values'):
        validate_production('action', v, [normal, returned], field_domain=field_domain)
    foreign = Production(SITE + '_undeclared', 4, 'dict', frozenset({'frontier_wait'}), False)
    with pytest.raises(ValueError, match='undeclared producer'):
        validate_production('action', v, [normal, foreign], field_domain=field_domain)


@pytest.mark.parametrize('mutation', ['missing', 'widened', 'overlap'])
def test_quota_union_cannot_be_weakened_or_made_ambiguous(mutation):
    registry = {'vocabularies': {
        'effective_action': {'values': ['normal_run']},
        'agent_scope_frontier_action': {'values': ['agent_scope_wait']},
    }, 'relations': {'shared_field_names': [{'field': 'effective_action', 'slots': [{
        'slot': 'should_run.effective_action',
        'vocabularies': ['effective_action', 'agent_scope_frontier_action'],
    }]}]}}
    assert quota_action_domain(registry) == {'normal_run', 'agent_scope_wait'}
    if mutation == 'missing':
        registry['relations']['shared_field_names'] = []
    elif mutation == 'widened':
        registry['relations']['shared_field_names'][0]['slots'][0]['vocabularies'].append('turn_route')
    else:
        registry['vocabularies']['agent_scope_frontier_action']['values'].append('normal_run')
    with pytest.raises(ValueError, match='anchored|disjoint'):
        quota_action_domain(registry)


def vocabulary():
    return {'values': ['run', 'wait'], 'producers': [SITE], 'owners': {'python': None},
            'literal_scan': {'field': 'action'}}


def row(value, *, site=SITE, unresolved=False, blocker=None):
    return Production(site, 1, 'return', frozenset([value]) if value else frozenset(), unresolved, blocker)


def test_owner_values_never_satisfy_production_liveness():
    with pytest.raises(ValueError, match='no observed producer'):
        validate_production('action', vocabulary(), [row('run')])


def test_undefined_producer_value_is_rejected():
    with pytest.raises(ValueError, match='unregistered values'):
        validate_production('action', vocabulary(), [row('run'), row('typo')])


def test_registering_an_unrelated_function_does_not_cover_a_writer():
    with pytest.raises(ValueError, match='undeclared producer sites'):
        validate_production('action', vocabulary(), [row('run'), row('wait', site=SITE.replace('emit', 'hidden'))])


def test_dynamic_path_remains_visible_and_cannot_supply_missing_value():
    with pytest.raises(ValueError, match='no observed producer'):
        validate_production('action', vocabulary(), [row('run'), row(None, unresolved=True, blocker='call_result')])
    unknown = validate_production('action', vocabulary(),
                                  [row('run'), row('wait'), row(None, unresolved=True, blocker='call_result')])
    # The reported entry names the site and why it stayed unknown. Passing the
    # blocker explicitly keeps a lost label from passing as the `other` fallback.
    assert unknown == [f'{SITE}:1 [call_result]']


def test_compatibility_values_must_have_no_observed_production():
    v = vocabulary()
    v['compatibility_only'] = {'wait': {'reason': 'Old reader', 'retirement': 'M1'}}
    assert validate_production('action', v, [row('run')]) == []
    with pytest.raises(ValueError, match='compatibility-only values are produced'):
        validate_production('action', v, [row('run'), row('wait')])


@pytest.mark.parametrize('source, expected', [
    ("function emit() { return {action: flag === 'condition' ? 'run' : 'wait'}; }", {'run', 'wait'}),
    ("function emit() { output['action'] = 'run'; output.action = 'wait'; }", {'run', 'wait'}),
    ("function read() { if (p.action === 'run') console.log('action'); }", set()),
    ("// action: 'comment'\nconst example = `action: 'example'`;", set()),
])
def test_typescript_parser_observes_results_not_context(source, expected):
    rows = collect_production(ROOT, vocabulary(), [SourceFile('loopx/control_plane/quota/probe.ts', '.ts', source)])
    assert set().union(*(r.values for r in rows)) == expected


def test_declared_return_is_scanned_in_real_python_syntax():
    v = vocabulary()
    v['return_producers'] = [SITE]
    rows = collect_production(ROOT, v, [SourceFile(SITE.split('::')[0], '.py', 'def emit():\n return "unregistered"\n')])
    with pytest.raises(ValueError, match='unregistered'):
        validate_production('action', v, rows)


@pytest.mark.parametrize('vocabulary_name, module, original', [
    ('turn_route', 'loopx/control_plane/quota/turn_envelope.ts', 'return "user_action_required";'),
    ('loop_disposition', 'loopx/control_plane/turn_driver/turn_contract_generated.py', 'return LoopDisposition(value)'),
])
def test_real_return_producer_rejects_an_unregistered_result(vocabulary_name, module, original):
    import json
    from loopx.semantics.inventory import load_sources
    v = json.loads((ROOT / 'loopx/semantics/vocabulary_v0.json').read_text(encoding='utf-8'))['vocabularies'][vocabulary_name]
    sources = load_sources(ROOT)
    replacement = 'return "unknown_action"'
    found = False
    mutated = []
    for source in sources:
        if source.path == module:
            assert original in source.text
            source = SourceFile(source.path, source.suffix, source.text.replace(original, replacement, 1))
            found = True
        mutated.append(source)
    assert found
    with pytest.raises(ValueError, match='producer writes unregistered values'):
        validate_production(vocabulary_name, v, collect_production(ROOT, v, mutated))


def test_real_turn_decoder_supplies_typed_input_witnesses():
    from loopx.semantics.production import probe_turn_result_input_domain
    values = ['validated_progress', 'validated_completion', 'repair_required',
              'replan_required', 'user_action_required', 'wait', 'iteration_failed',
              'host_failure', 'validation_failed', 'writeback_failed',
              'quota_spend_failed', 'terminal_closeout_failed']
    v = {'values': values, 'input_producer': 'loopx/control_plane/turn_driver/transaction.py::_result_kind'}
    rows = probe_turn_result_input_domain(v)
    assert {r.form for r in rows} == {'input_witness'}
    assert set().union(*(r.values for r in rows)) == set(values)
    assert all(not r.unresolved for r in rows)


@pytest.mark.parametrize('defect', ['constant_result', 'untyped_result', 'unknown_admitted'])
def test_input_witness_probe_rejects_decoder_contract_regressions(monkeypatch, defect):
    from types import SimpleNamespace
    from loopx.control_plane.turn_driver import transaction
    from loopx.semantics.production import probe_turn_result_input_domain
    original = transaction._result_kind

    def defective(value, errors):
        if defect == 'constant_result':
            return transaction.LoopXTurnResultKind.WAIT
        if defect == 'untyped_result':
            return SimpleNamespace(value=value)
        if value == 'unknown_result_kind':
            return transaction.LoopXTurnResultKind.WAIT
        return original(value, errors)

    monkeypatch.setattr(transaction, '_result_kind', defective)
    v = {'values': ['repair_required'], 'input_producer': 'loopx/control_plane/turn_driver/transaction.py::_result_kind'}
    with pytest.raises(ValueError, match='decoder'):
        probe_turn_result_input_domain(v)


def test_typescript_syntax_failure_reports_only_source_location():
    source = SourceFile('loopx/control_plane/quota/broken.ts', '.ts', 'const secret = "fixture-only";\nfunction invalid( {')
    with pytest.raises(ValueError, match=r'broken.ts:2: invalid TypeScript source') as error:
        collect_production(ROOT, vocabulary(), [source])
    assert 'fixture-only' not in str(error.value)


@pytest.mark.parametrize('suffix, text', [
    ('.py', 'def project(value):\n return {"action": value}\n'),
    ('.ts', 'function project(value) { return {action: value}; }'),
])
def test_generic_effect_files_are_scanned_without_widening_to_all_control_plane(suffix, text):
    effect = 'loopx/control_plane/effect_program' + suffix
    sibling = 'loopx/control_plane/unrelated' + suffix
    rows = collect_production(ROOT, vocabulary(), [SourceFile(effect, suffix, text), SourceFile(sibling, suffix, text)])
    assert {r.site.split('::')[0] for r in rows} == {effect}
    assert all(r.unresolved and not r.values for r in rows)
    with pytest.raises(ValueError, match='no observed producer'):
        validate_production('action', vocabulary(), rows)


@pytest.mark.parametrize('suffix,text', [
    ('.ts', 'function turn() { return {action: null}; }\nfunction quota(input) { return {action: input.action}; }'),
    ('.py', 'def turn():\n return {"action": None}\ndef quota(value):\n return {"action": value}\n'),
])
def test_effect_null_and_quota_passthrough_have_distinct_evidence(suffix, text):
    rows = collect_production(ROOT, vocabulary(), [SourceFile(
        'loopx/control_plane/effect_program' + suffix, suffix, text,
    )])
    assert {r.site.rsplit('::', 1)[1]: (r.values, r.unresolved) for r in rows} == {
        'turn': (frozenset(), False), 'quota': (frozenset(), True),
    }


def test_real_effect_adapters_are_observed_as_unresolved_passthrough():
    import json
    from loopx.semantics.inventory import load_sources

    v = json.loads((ROOT / 'loopx/semantics/vocabulary_v0.json').read_text(encoding='utf-8'))['vocabularies']['effective_action']
    v.pop('input_producer', None)  # Isolate static adapter evidence from the executed classifier witness.
    paths = {'loopx/control_plane/effect_program.py', 'loopx/control_plane/effect_program.ts'}
    owner = v['owners']['python'].split('::')[0]
    sources = [source for source in load_sources(ROOT) if source.path in paths | {owner}]
    rows = collect_production(ROOT, v, sources)
    assert {r.site.split('::')[0] for r in rows} == paths
    assert not set().union(*(r.values for r in rows))
    assert {r.site.split('::')[0] for r in rows if r.unresolved} == paths


def test_explicit_call_builder_metadata_binds_only_actual_tracked_parameters():
    v = vocabulary()
    v['owners']['python'] = 'loopx/control_plane/quota/owner.py::Action'
    v['call_producers'] = {'loopx/control_plane/quota/builder.py::emit': ['verdict']}
    sources = [
        SourceFile('loopx/control_plane/quota/owner.py', '.py', 'class Action:\n RUN="run"\n WAIT="wait"\n'),
        SourceFile('loopx/control_plane/quota/builder.py', '.py', 'def emit(verdict, *, reason):\n return {"verdict": verdict}\n'),
        SourceFile(SITE.split('::')[0], '.py', 'from .owner import Action\nfrom .builder import emit as output\ndef emit():\n output(Action.RUN, reason=Action.WAIT)\n'),
    ]
    rows = collect_production(ROOT, v, sources)
    assert set().union(*(r.values for r in rows)) == {'run'}
    v['call_producers']['loopx/control_plane/quota/builder.py::emit'] = ['nonexistent']
    with pytest.raises(ValueError, match='builder signature'):
        collect_production(ROOT, v, sources)


def test_registered_consumer_cannot_replace_a_removed_writer():
    v = vocabulary()
    owner = 'loopx/control_plane/quota/owner.py'
    v['owners']['python'] = owner + '::Action'
    sources = [
        SourceFile(owner, '.py', 'class Action:\n RUN="run"\n WAIT="wait"\n'),
        SourceFile(SITE.split('::')[0], '.py',
                   'from .owner import Action\ndef emit(packet):\n choices = (Action.RUN, Action.WAIT)\n return predicate(packet, choices)\n'),
    ]
    with pytest.raises(ValueError, match='no observed producer'):
        validate_production('action', v, collect_production(ROOT, v, sources))


def test_real_reexported_turn_owner_is_attributed_through_one_hop():
    import json
    from loopx.semantics.inventory import load_sources
    # driver imports LoopXTurnRoute from the generated owner and re-exports it;
    # the registered return producer must still resolve through that one hop.
    v = json.loads((ROOT / 'loopx/semantics/vocabulary_v0.json').read_text(encoding='utf-8'))['vocabularies']['turn_route']
    rows = collect_production(ROOT, v, load_sources(ROOT))
    site = 'loopx/control_plane/turn_driver/driver.py::_typed_route'
    resolved = {value for r in rows if r.site == site and not r.unresolved for value in r.values}
    assert 'user_action_required' in resolved


def test_input_witness_runs_only_for_the_anchored_site():
    from loopx.semantics.production import INPUT_WITNESSES
    values = ['validated_progress', 'validated_completion', 'repair_required',
              'replan_required', 'user_action_required', 'wait', 'iteration_failed',
              'host_failure', 'validation_failed', 'writeback_failed',
              'quota_spend_failed', 'terminal_closeout_failed']
    base = {'values': values, 'producers': [], 'owners': {'python': None}}
    assert collect_production(ROOT, {**base, 'input_producer': 'loopx/elsewhere.py::decode'}, []) == []
    anchored = {**base, 'input_producer': 'loopx/control_plane/turn_driver/transaction.py::_result_kind'}
    assert anchored['input_producer'] in INPUT_WITNESSES
    rows = collect_production(ROOT, anchored, [])
    assert {r.form for r in rows} == {'input_witness'}
    assert set().union(*(r.values for r in rows)) == set(values)


def test_reported_sites_carry_a_blocker_label_and_summarise():
    import runpy

    from loopx.semantics.inventory import load_sources

    smoke = runpy.run_path(str(ROOT / 'examples/semantic-vocabulary-drift-smoke.py'),
                           run_name='not_main')
    registry = smoke['load_registry']()
    sites = smoke['check_producers'](registry, load_sources(ROOT))
    assert sites, 'the repository still has unresolved producer sites to describe'
    assert all(site.endswith(']') and ' [' in site for site in sites)
    summary = smoke['summarise_blockers'](sites)
    counted = sum(int(part.split('=')[1]) for part in summary.split(','))
    assert counted == len(sites)
    # These two can never become evidence, so they must stay separable from the
    # paths a future slice could still resolve.
    assert 'argument_name_only=' in summary
    assert 'annotation_only=' in summary


def test_typescript_scan_names_the_missing_setup_step(monkeypatch):
    import subprocess

    from loopx.semantics import production

    source = [SourceFile('loopx/example.ts', '.ts', 'export const x = 1;\n')]
    monkeypatch.setattr(production, '_resolve_node_executable', lambda: None)
    with pytest.raises(ValueError, match='needs Node.js on PATH'):
        production.run_typescript_scan(ROOT, source, {})

    monkeypatch.setattr(production, '_resolve_node_executable', lambda: '/usr/bin/node')
    missing = "Error [ERR_MODULE_NOT_FOUND]: Cannot find package 'typescript' imported from x.mjs"
    monkeypatch.setattr(
        production.subprocess, 'run',
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 1, stdout='', stderr=missing),
    )
    with pytest.raises(ValueError) as raised:
        production.run_typescript_scan(ROOT, source, {})
    assert str(raised.value) == production.NPM_DEV_DEPENDENCIES_MISSING
    assert 'x.mjs' not in str(raised.value), 'parser stderr must never reach public diagnostics'


@pytest.mark.parametrize(("name", "expected"), [
    ("settlement_binding_kind", "todo"), ("effective_action", "normal_run"),
])
def test_executable_witness_uses_the_selected_node(name, expected, tmp_path, monkeypatch):
    from loopx.control_plane.runtime.node_probe import resolve_node_executable
    from loopx.semantics import production

    installed = resolve_node_executable()
    if installed is None:
        pytest.skip("Node required for the TypeScript witness")
    vocabulary = json.loads((ROOT / "loopx/semantics/vocabulary_v0.json").read_text())["vocabularies"][name]
    witness = production.INPUT_WITNESSES[vocabulary["input_producer"]]
    original_path = os.environ.get("PATH", "")
    monkeypatch.setenv("LOOPX_NODE_BIN", installed)
    monkeypatch.setenv("PATH", str(tmp_path))
    rows = witness(vocabulary)
    observed = set().union(*(row.values for row in rows))
    assert expected in observed
    assert observed <= set(vocabulary["values"])
    monkeypatch.setenv("PATH", original_path)
    monkeypatch.setenv("LOOPX_NODE_BIN", str(tmp_path / "missing-node"))
    with pytest.raises(ValueError, match="needs Node.js"):
        witness(vocabulary)


def test_typescript_batch_scan_matches_single_queries_and_preserves_syntax_boundary():
    from loopx.semantics import production

    valid = SourceFile(
        'loopx/control_plane/quota/batch_probe.ts',
        '.ts',
        'export function decide(ok: boolean) { const p = {effective_action: ok ? "run" : "wait"}; return p; }\n',
    )
    requests = [
        {
            'id': 'lit',
            'mode': 'literal_uses',
            'field': 'effective_action',
            'return_functions': [],
            'paths': [valid.path],
        },
        {
            'id': 'prod',
            'mode': 'production',
            'field': 'effective_action',
            'return_functions': [],
            'paths': [valid.path],
        },
        {
            'id': 'fu',
            'mode': 'field_uses',
            'fields': ['effective_action'],
            'paths': [valid.path],
        },
    ]
    batched = production.run_typescript_batch_scan(ROOT, [valid], requests)
    assert batched['lit'] == production.run_typescript_scan(
        ROOT, [valid], {'mode': 'literal_uses', 'field': 'effective_action', 'return_functions': []},
    )
    assert batched['prod'] == production.run_typescript_scan(
        ROOT, [valid], {'mode': 'production', 'field': 'effective_action', 'return_functions': []},
    )
    assert batched['fu'] == production.run_typescript_scan(
        ROOT, [valid], {'mode': 'field_uses', 'fields': ['effective_action']},
    )

    broken = SourceFile('loopx/control_plane/quota/broken_batch.ts', '.ts', 'const s = "secret";\nfunction invalid( {\n')
    finish = production.submit_typescript_batch_scan(
        ROOT,
        [valid, broken],
        [{'id': 'broken', 'mode': 'literal_uses', 'field': 'effective_action', 'paths': [broken.path]}],
    )
    with pytest.raises(ValueError, match=r'broken_batch\.ts:3: invalid TypeScript source') as err:
        finish()
    assert 'secret' not in str(err.value)


def test_resident_ts_server_times_out_reaps_worker_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.semantics import production

    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    pid_file = tmp_path / 'hung.pid'
    stub = scripts_dir / 'semantic_production_scan.mjs'
    stub.write_text(
        'import fs from "node:fs";\n'
        f'fs.writeFileSync({json.dumps(str(pid_file))}, String(process.pid), "utf8");\n'
        'if (process.argv.includes("--server")) {\n'
        '  process.stdin.on("data", () => {});\n'
        '  setInterval(() => {}, 1000);\n'
        '}\n',
        encoding='utf-8',
    )
    valid = SourceFile(
        'loopx/control_plane/quota/recovery_probe.ts',
        '.ts',
        'export function decide(ok: boolean) { return {effective_action: ok ? "run" : "wait"}; }\n',
    )
    query = {'mode': 'literal_uses', 'field': 'effective_action', 'return_functions': []}

    production._shutdown_ts_server()
    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(production, '_REPO_SCAN_SCRIPT', stub)
            scoped.setattr(production, '_DEFAULT_TS_SCAN_TIMEOUT_SECONDS', 0.25)
            started = time.monotonic()
            with pytest.raises(subprocess.TimeoutExpired):
                production.run_typescript_scan(tmp_path, [valid], query)
            elapsed = time.monotonic() - started
        assert elapsed < 2.0, f'timeout exceeded bounded deadline: {elapsed:.2f}s'
        assert production._TS_SERVER is None
        assert not production._TS_SERVER_LOCK.locked()
        hung_pid = int(pid_file.read_text(encoding='utf-8'))
        with pytest.raises(ProcessLookupError):
            os.kill(hung_pid, 0)

        recovered = production.run_typescript_scan(ROOT, [valid], query)
        assert recovered and recovered[0]['values'] == ['run', 'wait']
        assert not production._TS_SERVER_LOCK.locked()
    finally:
        production._shutdown_ts_server()


def test_resident_ts_server_rebuilds_after_corrupt_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.semantics import production

    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    stub = scripts_dir / 'semantic_production_scan.mjs'
    stub.write_text(
        'process.stdout.write("not-json\\n");\n'
        'process.stderr.write("broken worker stderr");\n'
        'process.exit(0);\n',
        encoding='utf-8',
    )
    valid = SourceFile(
        'loopx/control_plane/quota/corrupt_recovery_probe.ts',
        '.ts',
        'export function decide() { return {effective_action: "run"}; }\n',
    )
    query = {'mode': 'literal_uses', 'field': 'effective_action', 'return_functions': []}

    production._shutdown_ts_server()
    try:
        with monkeypatch.context() as scoped:
            scoped.setattr(production, '_REPO_SCAN_SCRIPT', stub)
            with pytest.raises(ValueError, match='TypeScript production parser failed'):
                production.run_typescript_scan(tmp_path, [valid], query)
        assert production._TS_SERVER is None
        assert not production._TS_SERVER_LOCK.locked()

        recovered = production.run_typescript_scan(ROOT, [valid], query)
        assert recovered and recovered[0]['values'] == ['run']
    finally:
        production._shutdown_ts_server()


def test_resident_ts_server_trickle_stdout_respects_deadline_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.semantics import production

    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    pid_file = tmp_path / 'trickle.pid'
    stub = scripts_dir / 'semantic_production_scan.mjs'
    stub.write_text(
        'import fs from "node:fs";\n'
        'import readline from "node:readline";\n'
        f'fs.writeFileSync({json.dumps(str(pid_file))}, String(process.pid), "utf8");\n'
        'const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });\n'
        'rl.on("line", (line) => {\n'
        '  const req = JSON.parse(line);\n'
        '  const slow = req.field === "slow_trickle";\n'
        '  process.stdout.write("{\\"ok\\":true,");\n'
        '  if (!slow) {\n'
        '    setTimeout(() => {\n'
        '      process.stdout.write("\\"result\\":[{\\"site\\":\\"s\\",\\"line\\":1,\\"form\\":\\"dict\\",\\"values\\":[\\"run\\"],\\"unresolved\\":false}]}\\n");\n'
        '    }, 30);\n'
        '    return;\n'
        '  }\n'
        '  const timer = setInterval(() => { process.stdout.write(" "); }, 25);\n'
        '  setTimeout(() => clearInterval(timer), 3000);\n'
        '});\n',
        encoding='utf-8',
    )
    valid = SourceFile(
        'loopx/control_plane/quota/trickle_probe.ts',
        '.ts',
        'export function decide() { return {effective_action: "run"}; }\n',
    )
    fast_query = {'mode': 'literal_uses', 'field': 'effective_action', 'return_functions': []}
    slow_query = {'mode': 'literal_uses', 'field': 'slow_trickle', 'return_functions': []}

    production._shutdown_ts_server()
    try:
        # Positive case: multi-chunk trickle response completing inside deadline succeeds.
        with monkeypatch.context() as scoped:
            scoped.setattr(production, '_REPO_SCAN_SCRIPT', stub)
            scoped.setattr(production, '_DEFAULT_TS_SCAN_TIMEOUT_SECONDS', 0.4)
            ok = production.run_typescript_scan(tmp_path, [valid], fast_query)
            assert ok and ok[0]['values'] == ['run']

        # Negative case 1: continuous trickle without newline fails at deadline and reaps worker.
        with monkeypatch.context() as scoped:
            scoped.setattr(production, '_REPO_SCAN_SCRIPT', stub)
            scoped.setattr(production, '_DEFAULT_TS_SCAN_TIMEOUT_SECONDS', 0.2)
            started = time.monotonic()
            with pytest.raises(subprocess.TimeoutExpired):
                production.run_typescript_scan(tmp_path, [valid], slow_query)
            assert time.monotonic() - started < 1.5
        assert production._TS_SERVER is None
        assert not production._TS_SERVER_LOCK.locked()
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text(encoding='utf-8')), 0)

        # Negative case 2: complete readable stdout returning after deadline still fails bounded.
        clock = {'now': 0.0}
        real_read = os.read

        def advancing_stdout_read(fd: int, n: int) -> bytes:
            data = real_read(fd, n)
            proc = production._TS_SERVER
            if proc is not None and proc.stdout is not None and fd == proc.stdout.fileno() and data:
                clock['now'] += 0.40
            return data

        with monkeypatch.context() as scoped:
            scoped.setattr(production, '_REPO_SCAN_SCRIPT', stub)
            scoped.setattr(production, '_DEFAULT_TS_SCAN_TIMEOUT_SECONDS', 0.25)
            scoped.setattr(production.time, 'monotonic', lambda: clock['now'])
            scoped.setattr(production.os, 'read', advancing_stdout_read)
            with pytest.raises(subprocess.TimeoutExpired):
                production.run_typescript_scan(tmp_path, [valid], fast_query)
        assert production._TS_SERVER is None
        assert not production._TS_SERVER_LOCK.locked()

        recovered = production.run_typescript_scan(ROOT, [valid], fast_query)
        assert recovered and recovered[0]['values'] == ['run']
    finally:
        production._shutdown_ts_server()


def test_resident_ts_server_stderr_drain_respects_deadline_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.semantics import production

    scripts_dir = tmp_path / 'scripts'
    scripts_dir.mkdir()
    pid_file = tmp_path / 'stderr.pid'
    stub = scripts_dir / 'semantic_production_scan.mjs'
    stub.write_text(
        'import fs from "node:fs";\n'
        'import readline from "node:readline";\n'
        f'fs.writeFileSync({json.dumps(str(pid_file))}, String(process.pid), "utf8");\n'
        'const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });\n'
        'rl.on("line", () => {\n'
        '  process.stderr.write("diagnostic-noise-line\\n");\n'
        '  process.stdout.write("{\\"ok\\":true,\\"result\\":[{\\"site\\":\\"s\\",\\"line\\":1,\\"form\\":\\"dict\\",\\"values\\":[\\"run\\"],\\"unresolved\\":false}]}\\n");\n'
        '});\n',
        encoding='utf-8',
    )
    valid = SourceFile(
        'loopx/control_plane/quota/stderr_probe.ts',
        '.ts',
        'export function decide() { return {effective_action: "run"}; }\n',
    )
    query = {'mode': 'literal_uses', 'field': 'effective_action', 'return_functions': []}

    production._shutdown_ts_server()
    try:
        # Positive case: small stderr alongside valid response succeeds inside deadline.
        with monkeypatch.context() as scoped:
            scoped.setattr(production, '_REPO_SCAN_SCRIPT', stub)
            scoped.setattr(production, '_DEFAULT_TS_SCAN_TIMEOUT_SECONDS', 0.5)
            ok = production.run_typescript_scan(tmp_path, [valid], query)
            assert ok and ok[0]['values'] == ['run']

        # Negative case: final stderr drain crossing shared deadline raises TimeoutExpired and reaps.
        clock = {'now': 0.0}
        real_read = os.read

        def advancing_stderr_read(fd: int, n: int) -> bytes:
            proc = production._TS_SERVER
            if proc is not None and proc.stderr is not None and fd == proc.stderr.fileno():
                clock['now'] += 0.65
            return real_read(fd, n)

        with monkeypatch.context() as scoped:
            scoped.setattr(production, '_REPO_SCAN_SCRIPT', stub)
            scoped.setattr(production, '_DEFAULT_TS_SCAN_TIMEOUT_SECONDS', 0.5)
            scoped.setattr(production.time, 'monotonic', lambda: clock['now'])
            scoped.setattr(production.os, 'read', advancing_stderr_read)
            with pytest.raises(subprocess.TimeoutExpired):
                production.run_typescript_scan(tmp_path, [valid], query)
        assert production._TS_SERVER is None
        assert not production._TS_SERVER_LOCK.locked()
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid_file.read_text(encoding='utf-8')), 0)

        recovered = production.run_typescript_scan(ROOT, [valid], query)
        assert recovered and recovered[0]['values'] == ['run']
    finally:
        production._shutdown_ts_server()
