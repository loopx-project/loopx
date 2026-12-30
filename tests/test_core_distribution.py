"""Opt-in installed-core qualification through real CLI processes and SQLite.

Build/install the standalone wheel in a clean environment and set
LOOPX_CORE_TEST_PYTHON to that environment's Python. All task preparation and
product invocation run from the installed artifact, isolated from this checkout.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import csv
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
GOAL = "loopx-turn-fixture"
AGENT = "codex-fixture"
HOST_SOURCE = '''import json,pathlib,sys
request=json.load(sys.stdin)
pathlib.Path('squares.json').write_text(json.dumps([n*n for n in range(8)]))
with pathlib.Path('host-invocations').open('a') as f:f.write('called\\n')
json.dump({'schema_version':'loopx_turn_result_v0','turn_key':request['turn_key'],
'result_kind':'validated_completion','completed_phases':['host_execute','typed_result'],
'classification':'verified_squares','recommended_action':'Read the checked result.',
'next_action':'Return the verified result.','delivery_batch_scale':'implementation',
'delivery_outcome':'outcome_progress','vision_unchanged_reason':'The requested squares remain the objective.',
'summary':'Produced squared integers zero through seven.',
'work_evidence':['artifact:squares.json'],'validation_evidence':['check:independent-squares']},sys.stdout)
'''
VALIDATOR_SOURCE = '''import json,os,pathlib,sys,time
json.load(sys.stdin)
if pathlib.Path('pause-validator').exists():
 pathlib.Path('validator-ready').write_text(str(os.getpid()))
 while pathlib.Path('pause-validator').exists():time.sleep(0.05)
raise SystemExit(0 if json.loads(pathlib.Path('squares.json').read_text())==[0,1,4,9,16,25,36,49] else 7)
'''


def _prepare_module():
    spec = importlib.util.spec_from_file_location(
        "core_distribution_prepare", REPOSITORY / "packages/loopx-core/prepare.py",
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_meta_staging_pins_the_split_release_without_runtime_files(tmp_path):
    from loopx import __version__
    from loopx.cli import build_parser

    staged = _prepare_module().prepare_meta_source(tmp_path / "meta-source")
    assert (staged / "VERSION").read_text(encoding="utf-8").strip() == __version__
    dependencies = (staged / "requires-release.txt").read_text(encoding="utf-8").splitlines()
    assert dependencies == [
        f"loopx-core=={__version__}",
        f"loopx-workspace=={__version__}",
        f"loopx-capability-agent-turn-recall=={__version__}",
        f"loopx-capability-benchmark-toolkit=={__version__}",
        f"loopx-capability-content-ops=={__version__}",
        f"loopx-capability-issue-fix=={__version__}",
        f"loopx-capability-material-lifecycle=={__version__}",
        f"loopx-capability-pull-request-review=={__version__}",
        f"loopx-capability-research=={__version__}",
        f"loopx-cli-compat=={__version__}",
    ]
    assert not (staged / "loopx").exists()

    compat = _prepare_module().prepare_cli_compat_source(tmp_path / "compat-source")
    assert (compat / "requires-release.txt").read_text(encoding="utf-8").splitlines() == dependencies[:-1]
    from loopx.python_install_owner import CLI_COMPAT_RESOURCES

    command_order = "loopx/cli-command-order.json"
    commands = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction))
    assert json.loads((compat / command_order).read_bytes()) == list(commands.choices)
    staged_files = {path.relative_to(compat).as_posix() for path in (compat / "loopx").rglob("*") if path.is_file()}
    assert staged_files == {*CLI_COMPAT_RESOURCES, command_order}
    for name in CLI_COMPAT_RESOURCES:
        assert (compat / name).read_bytes() == (REPOSITORY / name).read_bytes()


def _assert_companion_ownership(tmp_path, core, distribution, modules, resources, retained):
    def files(root):
        return {p.relative_to(root).as_posix() for p in (root / "loopx").rglob("*") if p.is_file()}

    prepare = _prepare_module()
    expected = {f"{module.replace('.', '/')}.py" for module in modules} | set(resources)
    selected = prepare._optional_capability_sources(prepare._tracked_loopx_sources(REPOSITORY))
    assert {p.as_posix() for p in selected[distribution]} == expected
    companion = files(prepare.prepare_capability_source(tmp_path / distribution, distribution))
    assert companion == expected
    core_files = files(core)
    assert companion.isdisjoint(core_files)
    assert set(retained) <= core_files


def test_core_and_material_lifecycle_bidirectional_staging_ownership(tmp_path, staged_core):
    from loopx.capabilities.material_lifecycle.catalog_entry import (
        MATERIAL_LIFECYCLE_MODULES,
        MATERIAL_LIFECYCLE_RESOURCES,
    )

    _assert_companion_ownership(
        tmp_path,
        staged_core,
        "loopx-capability-material-lifecycle",
        MATERIAL_LIFECYCLE_MODULES,
        MATERIAL_LIFECYCLE_RESOURCES,
        (
            "loopx/capabilities/material_lifecycle/__init__.py",
            "loopx/capabilities/material_lifecycle/catalog_entry.py",
            "loopx/capabilities/material_lifecycle/README.md",
            "loopx/capabilities/material_lifecycle/README.zh-CN.md",
        ),
    )


def test_core_and_content_ops_bidirectional_staging_ownership(tmp_path, staged_core):
    from loopx.capabilities.content_ops.catalog_entry import (
        CONTENT_OPS_MODULES,
        CONTENT_OPS_RESOURCES,
        VALUE_CONNECTORS_DOCS,
    )

    _assert_companion_ownership(
        tmp_path,
        staged_core,
        "loopx-capability-content-ops",
        CONTENT_OPS_MODULES,
        (*CONTENT_OPS_RESOURCES, *VALUE_CONNECTORS_DOCS),
        (
            "loopx/capabilities/content_ops/__init__.py",
            "loopx/capabilities/content_ops/catalog_entry.py",
            "loopx/capabilities/content_ops/surface.py",
            "loopx/capabilities/content_ops/README.md",
            "loopx/capabilities/value_connectors/__init__.py",
            "loopx/capabilities/value_connectors/catalog_entry.py",
            "loopx/capabilities/value_connectors/README.md",
        ),
    )


def _check_companion_resources(tmp_path, monkeypatch, distribution, modules, resources, inspect):
    from importlib.machinery import ModuleSpec
    from importlib.metadata import PathDistribution
    import loopx.python_install_owner as owner

    def metadata(name, requires=""):
        directory = tmp_path / f"{name.replace('-', '_')}-2.4.5.dist-info"
        directory.mkdir()
        (directory / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: 2.4.5\n{requires}", encoding="utf-8",
        )
        return directory

    info = metadata(distribution, "Requires-Dist: loopx-core==2.4.5\n")
    files = [*(module.replace(".", "/") + ".py" for module in modules), *resources]
    (info / "RECORD").write_text("".join(f"{path},,\n" for path in files), encoding="utf-8")
    for path in files:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch()
    installed = {"loopx-core": PathDistribution(metadata("loopx-core")), distribution: PathDistribution(info)}
    monkeypatch.setattr(owner, "_lookup_distribution", lambda name: (installed.get(name), False))
    monkeypatch.setattr(owner, "__file__", str(tmp_path / "loopx/python_install_owner.py"))
    monkeypatch.setattr(owner, "find_spec", lambda name: ModuleSpec(
        name, loader=None, origin=str(tmp_path.joinpath(*name.split(".")).with_suffix(".py")),
    ))
    assert inspect(builtin_cli_present=False)["ready"] is True
    for resource in resources:
        target = tmp_path / resource
        target.unlink()
        state = inspect(builtin_cli_present=False)
        assert state["installed"] is True and state["ready"] is False, resource
        assert list(state["missing_resources"]) == [resource]
        target.touch()
        assert inspect(builtin_cli_present=False)["ready"] is True, resource


def test_core_staging_excludes_workspace_and_reuses_kernel_bytes(staged_core):
    staged = staged_core
    for name in (
        "chat", "web", "canary", "cli.py", "chat.py", "cli_commands/canary.py",
        "cli_commands/canary_release_qualification.py", "control_plane/testing",
        "cli_commands/goal_channel.py", "cli_commands/goal_channel_operation.py",
    ):
        assert not (staged / "loopx" / name).exists()
    # Chat UI/store modules are excluded; the typed action authority is Core-owned.
    assert not any((staged / "loopx").glob("chat_*.py"))
    package = staged / "loopx"
    assert {file.name for file in (package / "capabilities/benchmark_toolkit").iterdir()} == {
        "README.md", "catalog_entry.py", "four_arm_contract.py",
    }
    assert not list((package / "cli_commands").glob("benchmark_*.py"))
    assert not (package / "presentation/research_analysis_api.py").exists()
    assert not (package / "presentation/runtime_workspace.py").exists()
    for name in (
        "managed_inbox_read.py",
        "steward_turn.py",
        "steward_turn_common.py",
        "steward_turn_context.py",
        "steward_turn_execution.py",
        "steward_turn_recovery.py",
    ):
        assert not (package / "capabilities/native_chat" / name).exists()
    for name in ("entrypoint.py", "control_plane/collaboration/action_store.py", "control_plane/turn_driver/executor.py",
                 "control_plane/coordination/sqlite_authority_store.ts",
                 "hosts/zcode_goal_mode/images/native-error-mobile.png",
                 "hosts/zcode_goal_mode/images/native-quota-desktop.png",
                 "extensions/lark/extension.toml"):
        assert (staged / "loopx" / name).read_bytes() == (REPOSITORY / "loopx" / name).read_bytes()
    lark_sources = [
        path for path in (REPOSITORY / "packages/loopx-lark/src").rglob("*") if path.is_file()
    ]
    assert (REPOSITORY / "packages/loopx-lark/src/vendor/agent-lark-ui/index.mjs") in lark_sources
    for module in lark_sources:
        assert (package / module.relative_to(REPOSITORY)).read_bytes() == module.read_bytes()
    assert not (staged / ".loopx").exists()
    assert not (staged / "tests").exists()
    skill = Path("skills/loopx-project/SKILL.md")
    assert (staged / skill).read_bytes() == (REPOSITORY / skill).read_bytes()
    assert not (staged / "skills/loopx-pr-merge").exists()
    recall = staged / "loopx/capabilities/agent_turn_recall"
    for name in ("core.py", "cli.py", "turn_memory.py"):
        assert not (recall / name).exists()
    for name in ("catalog_entry.py", "runtime.py"):
        assert (recall / name).is_file()
    review = staged / "loopx/capabilities/pr_review_queue"
    assert {path.name for path in review.iterdir()} == {
        "__init__.py", "catalog_entry.py", "goal_configuration.py", "machine_defaults.py",
        "markdown_images.py", "order.py", "review_body.py", "scheduling.py", "README.md",
    }
    assert not (staged / "loopx/cli_commands/pr_review.py").exists()
    assert not (staged / "loopx/pr_review.py").exists()
    assert not (staged / "loopx/pr_review_merge_readiness.py").exists()


def test_core_staging_has_zero_unconditional_optional_wheel_imports(tmp_path, staged_core):
    prepare = _prepare_module()
    staged = staged_core
    optional_sources = set().union(*prepare._optional_capability_sources(
        prepare._tracked_loopx_sources(REPOSITORY)
    ).values())

    def _mod_name(path: Path) -> str:
        parts = list(path.with_suffix("").parts)
        return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)

    optional_modules = {_mod_name(p) for p in optional_sources if p.suffix == ".py"}

    _assert_import_isolation(staged, optional_modules)
    # Check Workspace sources without building the browser bundle.
    from loopx.capabilities.content_ops.catalog_entry import CONTENT_OPS_MODULES

    workspace = tmp_path / "workspace"
    for rel in prepare._tracked_loopx_sources(REPOSITORY):
        if rel.suffix == ".py" and prepare._workspace_source(rel):
            (workspace / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPOSITORY / rel, workspace / rel)
    _assert_import_isolation(workspace, set(CONTENT_OPS_MODULES))


def _assert_import_isolation(staged: Path, optional_modules: set[str]) -> None:
    import ast

    def _imported_targets(node: ast.AST, mod_parts: list[str]) -> list[str]:
        if isinstance(node, ast.Import):
            return [alias.name for alias in node.names]
        if isinstance(node, ast.ImportFrom):
            base = mod_parts[:-node.level] if node.level else []
            mod = ".".join([*base, *([node.module] if node.module else [])])
            return [mod, *(f"{mod}.{a.name}" for a in node.names if mod)]
        return []

    def _scan(stmts: list[ast.stmt], mod_parts: list[str], offenders: list[str], rel: str) -> None:
        for stmt in stmts:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                for target in _imported_targets(stmt, mod_parts):
                    if target in optional_modules or target.startswith(prefixes):
                        offenders.append(f"{rel}:{stmt.lineno}->{target}")
            elif isinstance(stmt, ast.ClassDef):
                _scan(stmt.body, mod_parts, offenders, rel)
            elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.With, ast.AsyncWith, ast.While)):
                if isinstance(stmt, ast.If) and ast.unparse(stmt.test) in {"TYPE_CHECKING", "typing.TYPE_CHECKING"}:
                    continue
                _scan(stmt.body, mod_parts, offenders, rel)
                if not isinstance(stmt, (ast.With, ast.AsyncWith)):
                    _scan(stmt.orelse, mod_parts, offenders, rel)
            elif isinstance(stmt, ast.Try):
                if not any(h.type and ast.unparse(h.type) in {"ModuleNotFoundError", "ImportError"}
                           for h in stmt.handlers):
                    _scan(stmt.body, mod_parts, offenders, rel)
                for handler in stmt.handlers:
                    _scan(handler.body, mod_parts, offenders, rel)
                _scan(stmt.orelse, mod_parts, offenders, rel)
                _scan(stmt.finalbody, mod_parts, offenders, rel)

    prefixes = tuple(name + "." for name in optional_modules)
    offenders: list[str] = []
    for py_file in sorted((staged / "loopx").rglob("*.py")):
        rel = py_file.relative_to(staged)
        parts = list(rel.with_suffix("").parts)
        _scan(ast.parse(py_file.read_text(encoding="utf-8")).body, parts, offenders, rel.as_posix())
    assert offenders == []


def test_installed_core_checks_queue_source_without_workspace(core_python, tmp_path):
    script = '''
import sys
from loopx.capabilities.native_chat.queued_admission import unbound_input_source_denial

assert unbound_input_source_denial({}) is None
assert unbound_input_source_denial({"steward_context": {}})
for audience in ("bound_owner", "bound_group"):
    assert unbound_input_source_denial({"project_context": {"audience": audience}})
assert "loopx.chat" not in sys.modules
'''
    checked = subprocess.run(
        [core_python, "-I", "-c", script], cwd=tmp_path,
        env=_environment(core_python), capture_output=True, text=True, timeout=45,
    )
    assert checked.returncode == 0, (checked.stdout, checked.stderr)


def test_installed_core_retains_module_imports_without_optional_wheels(core_python, tmp_path):
    script = '''
import importlib, importlib.metadata as m
try:
    m.distribution("loopx-capability-issue-fix")
except m.PackageNotFoundError:
    pass
else:
    raise SystemExit(0)
for name in (
    "loopx.cli_commands.update_artifact",
    "loopx.capabilities.reward_memory.cli",
    "loopx.capabilities.content_ops.surface",
    "loopx.extensions.lark.conversation_identity",
    "loopx.extensions.lark.private_topic_lanes",
    "loopx.extensions.lark.reviewer_notification",
    "loopx.capabilities.issue_fix.pr_lifecycle",
    "loopx.capabilities.native_chat.github_pr_evidence",
    "loopx.control_plane.status.goal_source",
):
    importlib.import_module(name)
from loopx.control_plane.chat_turn_acceptance import CHAT_IMAGE_MAX_COUNT
from loopx.extensions.lark import private_answer_images
assert private_answer_images.CHAT_IMAGE_MAX_COUNT == CHAT_IMAGE_MAX_COUNT
from loopx.cli_commands.update_artifact import standalone_source
assert "REPOSITORY_PATTERN = " in standalone_source()
'''
    checked = subprocess.run(
        [core_python, "-I", "-c", script], cwd=tmp_path,
        env=_environment(core_python), capture_output=True, text=True, timeout=45,
    )
    assert checked.returncode == 0, (checked.stdout, checked.stderr)


def test_installed_core_reads_goal_source_without_workspace(core_python, tmp_path):
    from tests.presentation.test_runtime_workspace import Source, get, serving

    def read(server, operation, *arguments, expected=0):
        result = subprocess.run(
            [core_python, "-I", "-m", "loopx.control_plane.status.goal_source",
             operation, "--endpoint", server.status_url, *arguments],
            cwd=tmp_path, env=_environment(core_python),
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == expected, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    absent = subprocess.run(
        [core_python, "-I", "-c", "import importlib.util;"
         "assert importlib.util.find_spec('loopx.chat') is None"],
        cwd=tmp_path, env=_environment(core_python),
        capture_output=True, text=True, timeout=30,
    )
    assert absent.returncode == 0, (absent.stdout, absent.stderr)
    source = Source("original")
    with serving(source, tmp_path) as server, serving(Source("other"), tmp_path) as other:
        description = read(server, "describe")
        assert description["read_only"] and not description["operations"]["analysis"]
        goals = read(server, "goals")
        assert goals["source"]["namespace"] == source.namespace
        assert goals["items"][0]["id"] == "shared-goal"
        assert read(server, "status")["status"]["run_history"] == get(server)[1]["run_history"]
        page = read(server, "history", "--goal-id", "shared-goal")
        assert page["total"] == 91 and page["next_cursor"]
        cursor, rows = page["next_cursor"], page["items"]
        while page["next_cursor"]:
            page = read(server, "history", "--goal-id", "shared-goal", "--cursor", page["next_cursor"])
            rows += page["items"]
        assert len(rows) == len({row["event_id"] for row in rows}) == 91
        assert all(row["title"] == "original" for row in rows)
        for target, operation, arguments in (
            (server, "status", ["--source-namespace", "0" * 64]),
            (server, "history", ["--goal-id", "another"]),
            (other, "history", ["--goal-id", "shared-goal", "--cursor", cursor]),
        ):
            assert read(target, operation, *arguments, expected=1)["ok"] is False


def test_installed_core_meters_opt_in_folds_without_tiktoken(core_python, tmp_path):
    if shutil.which("node") is None:
        pytest.skip("installed offline fold metering requires Node")
    script = """
from importlib.metadata import distribution
from pathlib import Path
import sys

from loopx.control_plane import effect_runtime
from loopx.control_plane.turn_driver.epoch_prefetch import count_verifiable_tokens

sys.modules["tiktoken"] = None
base = "loopx/control_plane/"
entries = {str(item) for item in distribution("loopx-core").files or ()}
for relative in ("measure-worker.cjs", "meter_assets/LICENSE", "meter_assets/data/Unicode-LICENSE.txt"):
    assert base + relative in entries, relative
assert count_verifiable_tokens("hello world") is None
assert not list(Path.cwd().glob("loopx-effect-runtime-*"))
try:
    result = count_verifiable_tokens("hello world", allow_fold_fallback=True)
    assert result == (2, {"name": "gpt-tokenizer", "version": "4.1.2", "encoding": "o200k_base"}), result
    assert count_verifiable_tokens("x" * (1024 * 1024 + 1), allow_fold_fallback=True) is None
finally:
    effect_runtime.restart_effect_runtime(wait_for_exit=True)
"""
    env = _environment(core_python, {
        "LOOPX_EFFECT_RUNTIME_TRANSPORT": "tcp",
        "TMPDIR": str(tmp_path), "TMP": str(tmp_path), "TEMP": str(tmp_path),
    })
    checked = subprocess.run(
        [core_python, "-I", "-c", script], cwd=tmp_path, env=env,
        capture_output=True, text=True, timeout=45,
    )
    assert checked.returncode == 0, (checked.stdout, checked.stderr)


def test_installed_core_antigravity_watchdog_uses_the_packaged_transport(core_python, tmp_path):
    script = """
import argparse, json, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from loopx.hosts.agy import host_runtime
from loopx.paths import global_registry_path

host_runtime._discover_endpoint = lambda: None
assert host_runtime.heartbeat_tick(argparse.Namespace())['reason'] == 'language_server_unavailable'

runtime = Path.cwd() / 'runtime'
runtime.mkdir()
registry = global_registry_path(runtime)
registry.write_text(json.dumps({'goals': [{'id': 'review', 'repo': str(Path.cwd()), 'coordination': {
    'registered_agents': ['reviewer'],
    'thread_agent_bindings': [{'host_surface': 'agy', 'thread_id': 'fixture-thread', 'agent_id': 'reviewer'}],
}}]}), encoding='utf-8')
args = argparse.Namespace(registry='@host-global', runtime_root=str(runtime), goal_id='review',
                          agent_id='reviewer', conversation_id='fixture-thread')
route = host_runtime._watchdog_route(args)
assert route.registry == registry and route.runtime_root == runtime
args.conversation_id = 'unbound-thread'
assert host_runtime._watchdog_route(args) is None

received = []

class LanguageServer(BaseHTTPRequestHandler):
    def do_POST(self):
        assert self.path.endswith('/SendUserCascadeMessage')
        received.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{}')

with ThreadingHTTPServer(('127.0.0.1', 0), LanguageServer) as server:
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        host_runtime._send_wake_message(f'http://127.0.0.1:{server.server_port}',
                                        'synthetic-csrf', 'fixture-thread', 'fixture wake')
    finally:
        server.shutdown()
        worker.join(timeout=5)
assert received == [{'cascadeId': 'fixture-thread', 'items': [{'text': 'fixture wake'}]}]
assert 'loopx.chat.agent' not in sys.modules
assert 'loopx.chat' not in sys.modules
"""
    checked = subprocess.run(
        [core_python, "-I", "-c", script], cwd=tmp_path,
        env=_environment(core_python), capture_output=True, text=True, timeout=15,
    )
    assert checked.returncode == 0, (checked.stdout, checked.stderr)


@pytest.fixture
def core_python(tmp_path):
    value = os.environ.get("LOOPX_CORE_TEST_PYTHON")
    if not value:
        pytest.skip("set LOOPX_CORE_TEST_PYTHON to a clean installed core environment")
    executable = Path(value).absolute()
    assert executable.is_file(), executable
    # Every selected qualification caller must use the installed Core owner,
    # including when the separate identity test was not selected.
    script = '''import importlib.metadata as m,json,loopx
from pathlib import Path
installed=m.distribution('loopx-core')
assert installed.version==loopx.__version__
try:m.distribution('loopx')
except m.PackageNotFoundError:pass
else:raise AssertionError('the ordinary distribution must not be installed')
direct_url=json.loads(installed.read_text('direct_url.json') or '{}')
assert not direct_url.get('dir_info',{}).get('editable',False),'editable Core is not installed qualification'
recorded=next((entry for entry in installed.files or () if entry.as_posix()=='loopx/__init__.py'),None)
assert recorded is not None,'the installed Core RECORD must own loopx/__init__.py'
package=Path(loopx.__file__).resolve()
record_path=Path(installed.locate_file(recorded)).resolve()
assert record_path==package,('imported namespace is not owned by installed Core',str(package),str(record_path))
assert package.is_relative_to(Path(installed.locate_file('')).resolve()),'Core namespace resolves outside its installed location'
'''
    probe = subprocess.run([str(executable), "-I", "-c", script], cwd=tmp_path,
        env=_environment(str(executable)), capture_output=True, text=True, timeout=30)
    assert probe.returncode == 0, (
        "LOOPX_CORE_TEST_PYTHON must select a clean installed loopx-core distribution",
        probe.stdout, probe.stderr,
    )
    return str(executable)


def _command(python, arguments):
    # -I excludes PYTHONPATH and the current directory. No product import may
    # resolve to the parent test's editable source checkout.
    source = "import json,sys;from loopx.entrypoint import main;code=main(json.loads(sys.argv[1]));"
    if any(arguments[index:index + 2] == ["turn", "run-once"] for index in range(len(arguments) - 1)):
        source += "assert 'loopx.capabilities.multi_subagent.native_child_receipts' not in sys.modules;"
        source += "assert 'loopx.capabilities.multi_subagent.codex_host_capacity' not in sys.modules;"
        # These task fixtures leave reward memory disabled. Check the executed
        # CLI and replay rather than inferring their closure from helper tests.
        source += ("assert 'loopx.capabilities.reward_memory.runtime_hooks' not in sys.modules;"
                   "assert 'loopx.capabilities.reward_memory.read_authority' not in sys.modules;")
        # The same fixture has no report subscription. The original Turn and replay
        # must both finish without loading report scheduling or delivery.
        report_modules = tuple(
            f"loopx.capabilities.periodic_report.{module}"
            for module in ("cadence_runtime", "pending_intent", "post_writeback_hook", "profile", "bindings", "adapters")
        )
        source += f"loaded_report_modules = set({report_modules!r}).intersection(sys.modules);"
        source += "assert not loaded_report_modules, sorted(loaded_report_modules);"
        source += "assert 'loopx.capabilities.change_quality.receipt' not in sys.modules;"
    # Both fixture stores leave VerifyTree packs unconfigured. Inspection still
    # needs their public descriptor, but neither path should load pack execution.
    if any(arguments[i:i + 2] in (["turn", "run-once"], ["capability", "inspect"])
           for i in range(len(arguments) - 1)):
        source += "assert 'loopx.capabilities.machine_configuration.verify_tree_packs' not in sys.modules;"
    return [python, "-I", "-c", source + "raise SystemExit(code)", json.dumps(arguments)]


def _environment(python, overrides=None):
    env = {**os.environ, "PATH": str(Path(python).parent) + os.pathsep + os.environ.get("PATH", ""),
           **(overrides or {}), "LOOPX_USAGE_PING": "0"}
    env.pop("PYTHONPATH", None)
    return env


@pytest.mark.parametrize("global_mirror", [False, True])
def test_installed_core_inspects_remote_authority_without_checkout(core_python, tmp_path, global_mirror):
    from tests.control_plane.remote_authority_inspection_fixture import (
        CREDENTIAL, bind_remote_authority, remote_authority_service, write_global_registry_mirror,
    )

    registry = tmp_path / "projects.json"
    runtime = tmp_path / "runtime"
    with remote_authority_service(tmp_path, "fixture-actor") as (config, control):
        # A synthetic registered binding is all inspection needs; no local task
        # creation, cloud package, examples tree or editable source installation.
        registry.write_text(json.dumps({"goals": [{"id": "fixture-goal",
            "registered_agents": ["fixture-actor"], "remote_authority": config}]}), encoding="utf-8")
        invoked_registry = write_global_registry_mirror(registry, tmp_path / "shared-runtime") if global_mirror else registry
        before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        arguments = ["--registry", str(invoked_registry), "--runtime-root", str(runtime),
                     "remote-authority", "inspect", "--goal-id", "fixture-goal",
                     "--agent-id", "fixture-actor", "--format", "json"]
        for mode, reason in (("found", "read_verified"), ("denied", "scope_denied"),
                             ("http", "http"), ("invalid", "response_invalid")):
            control["mode"] = mode
            result = _run(core_python, arguments, tmp_path,
                environment={"LOOPX_AUTHORITY_CREDENTIAL": CREDENTIAL}, expected=0 if mode == "found" else 1)
            packet = json.loads(result.stdout)
            assert packet["reason_code"] == f"remote_authority_{reason}"
            assert packet["execution_admitted"] is False
            assert CREDENTIAL not in result.stdout + result.stderr
            assert config["endpoint"] not in result.stdout + result.stderr
            assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
            assert not runtime.exists()
        assert len(control["requests"]) == 4
        bind_remote_authority(registry, "fixture-goal", {**config, "enabled": False})
        before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
        disabled = _run(core_python, arguments, tmp_path,
            environment={"LOOPX_AUTHORITY_CREDENTIAL": CREDENTIAL}, expected=1)
        assert json.loads(disabled.stdout)["reason_code"] == "remote_authority_disabled"
        assert len(control["requests"]) == 4
        assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}


def _run(python, arguments, cwd, *, environment=None, expected=0, stdin=None):
    result = subprocess.run(_command(python, arguments), cwd=cwd,
        env=_environment(python, environment),
        input=stdin, capture_output=True, text=True, timeout=90)
    assert result.returncode == expected, (result.stdout, result.stderr)
    return result


@pytest.fixture
def without_node(case_mktemp):
    directory = case_mktemp("no-node")
    empty_path = directory / "bin"
    empty_path.mkdir()
    # A separate runtime locator also excludes a previously started daemon.
    return {
        "PATH": str(empty_path),
        "TMPDIR": str(directory),
        "TEMP": str(directory),
        "TMP": str(directory),
        "LOOPX_REGISTRY": "",
        "LOOPX_NODE_BIN": "",
    }


@pytest.mark.parametrize("configured", [False, True])
def test_installed_core_reads_empty_status_without_node(core_python, tmp_path, without_node, configured):
    registry = tmp_path / "registry.json"
    prefix = ["--runtime-root", str(tmp_path / "runtime")]
    if configured:
        registry.write_text('{"schema_version": 1, "goals": []}', encoding="utf-8")
        (tmp_path / "runtime").mkdir()
        prefix += ["--registry", str(registry)]
    arguments = [*prefix, "status", "--format", "json"]

    payload = json.loads(_run(core_python, arguments, tmp_path, environment=without_node).stdout)
    assert payload["ok"] is True
    assert payload["goal_count"] == 0
    assert payload["diagnostic_code"] == "node_unavailable"
    assert "projection_envelope" not in payload
    assert not (tmp_path / ".loopx").exists()

    if configured:
        full = json.loads(_run(
            core_python, [*arguments, "--write-projection-cache"], tmp_path,
            environment=without_node, expected=1,
        ).stdout)
        assert full["diagnostic_code"] == "node_unavailable"
        assert "projection_cache" not in full


def test_installed_core_empty_status_preserves_invalid_node_diagnostic(core_python, tmp_path, without_node):
    # A launcher that works but returns a non-Node version is a distinct failure.
    result = _run(
        core_python, ["--runtime-root", str(tmp_path / "runtime"), "status", "--format", "json"], tmp_path,
        environment={**without_node, "LOOPX_NODE_BIN": core_python}, expected=1,
    )
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["diagnostic_code"] == "node_probe_invalid_version"
    assert "projection_envelope" not in payload


def test_installed_core_connect_reports_missing_node_before_writes(core_python, tmp_path, without_node):
    registry = tmp_path / ".loopx" / "registry.json"
    result = _run(core_python, [
        "--registry", str(registry), "--runtime-root", str(tmp_path / "runtime"), "--format", "json",
        "connect", "--project", str(tmp_path), "--goal-id", GOAL, "--no-global-sync",
    ], tmp_path, environment=without_node, expected=1)
    assert json.loads(result.stdout)["diagnostic_code"] == "node_unavailable"
    assert not registry.exists()


def _resume_without_adapter(arguments, turn_key, *, needs_validator):
    omit = {"--host-adapter-command-json", "--host-adapter-request-schema"}
    if not needs_validator:
        omit.add("--validation-command-json")
    return [
        argument for index, argument in enumerate(arguments)
        if argument not in omit and (index == 0 or arguments[index - 1] not in omit)
    ] + ["--resume-turn-key", turn_key]


def test_installed_core_preserves_published_console_scripts(core_python, tmp_path, without_node):
    published = tomllib.loads((REPOSITORY / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    probe = """import json
from importlib.metadata import distribution
print(json.dumps({entry.name: entry.value for entry in distribution("loopx-core").entry_points
                  if entry.group == "console_scripts"}))
"""
    environment = _environment(core_python, without_node)
    scripts = subprocess.run([core_python, "-I", "-c", probe], cwd=tmp_path, env=environment,
                             capture_output=True, text=True, check=True, timeout=30)
    assert json.loads(scripts.stdout) == published

    for command in published:
        launcher = Path(core_python).with_name(f"{command}.exe" if os.name == "nt" else command)
        result = subprocess.run([launcher, "--help"], cwd=tmp_path, env=environment,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, (command, result.stdout, result.stderr)
        assert "usage:" in result.stdout.lower(), (command, result.stdout)
        if command == "loopx-lark-provider":
            # @loopx/lark provider doctor verifies the TypeScript runtime and fails closed without Node.
            no_node = subprocess.run([launcher, "--doctor"], cwd=tmp_path, env=environment,
                                     capture_output=True, text=True, timeout=30)
            assert no_node.returncode == 2, (no_node.stdout, no_node.stderr)
            assert "TsExtensionRuntimeUnavailableError" in no_node.stderr, no_node.stderr
            with_node = subprocess.run([launcher, "--doctor"], cwd=tmp_path, env=_environment(core_python),
                                       capture_output=True, text=True, timeout=30)
            assert with_node.returncode == 0, (with_node.stdout, with_node.stderr)


def test_installed_core_leased_delegation_launcher_uses_packaged_cli(core_python, tmp_path, without_node):
    result = subprocess.run(
        [core_python, "-P", "-m", "loopx.control_plane.turn_driver.delegated_cli", "--help"],
        cwd=tmp_path, env=_environment(core_python, without_node),
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "usage:" in result.stdout.lower()


def test_installed_core_identity_help_and_unavailable_workspace(core_python, tmp_path):
    script = '''import importlib.util as u,json,loopx
from pathlib import Path
for name in ('loopx.cli','loopx.chat','loopx.web','loopx.canary'):assert u.find_spec(name) is None,name
for name in ('loopx.cli_commands.canary',
             'loopx.cli_commands.canary_release_qualification', 'loopx.control_plane.testing',
             'loopx.cli_commands.goal_channel', 'loopx.cli_commands.goal_channel_operation',
             'loopx.capabilities.benchmark_toolkit.native_codex_goal',
             'loopx.capabilities.benchmark_toolkit.experiment_board',
             'loopx.capabilities.benchmark_toolkit.trajectory_assessment_store',
             'loopx.cli_commands.benchmark_dispatch','loopx.presentation.research_analysis_api',
             'loopx.presentation.runtime_workspace'):
    assert u.find_spec(name) is None,name
from loopx.release_manifest import _distribution_runtime_fingerprint
assert _distribution_runtime_fingerprint() is not None
from loopx import doctor
assert doctor.python_distribution_install(Path(doctor.__file__))['distribution_name']=='loopx-core'
print(json.dumps({'package':str(Path(loopx.__file__).resolve())}))
'''
    probe = subprocess.run([core_python, "-I", "-c", script], cwd=tmp_path,
        env=_environment(core_python), capture_output=True, text=True, timeout=30)
    assert probe.returncode == 0, probe.stderr
    assert not Path(json.loads(probe.stdout)["package"]).is_relative_to(REPOSITORY)
    help_text = _run(core_python, ["--help"], tmp_path, environment={"PATH": str(tmp_path)}).stdout
    assert "loopx connect --help" in help_text and "loopx turn run-once --help" in help_text
    assert "preset list" not in help_text and "loopx start-goal --guided" in help_text
    reference = json.loads(_run(core_python, ["commands", "--format", "json"], tmp_path).stdout)
    commands = [entry["command"] for group in reference["groups"] for entry in group["commands"]]
    assert "loopx configure-goal --help" in commands
    assert not any(
        command.startswith(("loopx dashboard", "loopx chat", "loopx canary", "loopx explore"))
        for command in commands
    )
    _run(core_python, ["--version"], tmp_path, environment={"PATH": str(tmp_path)})
    _run(core_python, ["--format", "json", "--version"], tmp_path)
    invalid = _run(core_python, ["--format", "invalid", "--version"], tmp_path, expected=2)
    assert "invalid choice" in invalid.stderr
    for blocked in (
        ["dashboard"], ["explore", "--help"], ["explore", "worker-branch-plan", "--help"],
        ["canary", "release-qualification", "--help"],
    ):
        refusal = _run(core_python, blocked, tmp_path, expected=2)
        assert "unavailable in the standalone core" in refusal.stderr
    reader_help = _run(core_python, ["explore", "turn-context", "--help"], tmp_path)
    assert "--result-revision" in reader_help.stdout
    assert not list(tmp_path.iterdir())


def test_installed_core_lark_inbox_uses_local_provider_authority(core_python, tmp_path):
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}', encoding="utf-8")
    route = ["--registry", str(registry), "--runtime-root", str(tmp_path / "runtime")]
    config = tmp_path / ".loopx" / "config" / "lark-inbox.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({
        "schema_version": "lark_event_inbox_config_v0",
        "enabled": True,
        "inbox_dir": ".loopx/inbox/feedback",
        "capture_scope": "configured_chat_all",
        "reply": {
            "enabled": True,
            "sender_profile": "fixture-bot",
            "sender_identity": "bot",
            "bot_display_name": "Fixture Bot",
            "chat_id": "oc_topic_fixture",
            "placement_policy": "source_context",
            "received_reaction_emoji": "",
        },
    }), encoding="utf-8")

    def run(*args, expected=0, stdin=None):
        result = _run(core_python, [*route, "--format", "json", *args], tmp_path,
                      expected=expected, stdin=stdin)
        return json.loads(result.stdout)

    def inbox(action, *args, expected=0, stdin=None):
        return run("lark-inbox", action, "--project", str(tmp_path),
                   "--config", str(config), *args, expected=expected, stdin=stdin)

    invalid = _run(core_python, [*route, "lark-inbox", "drain", "--limit", "invalid"],
                   tmp_path, expected=2)
    assert "argument --limit: invalid int value" in invalid.stderr
    event_id = "om_message_fixture"
    event = json.dumps({
        "schema_version": "lark_event_inbox_event_v0",
        "message_id": event_id,
        "chat_id": "oc_topic_fixture",
        "parent_id": "om_topic_root_fixture",
        "root_id": "om_topic_root_fixture",
        "content": "Please review this example.",
    })
    stored = tmp_path / ".loopx" / "inbox" / "feedback" / f"{event_id}.json"
    refusal = inbox("ingest", "--execute", expected=1, stdin=event)
    assert "not installed" in refusal["error"]
    assert not stored.exists()

    install = run("extension", "install", "--bundled", "loopx-lark", "--execute")
    assert install["doctor"]["verified"] is True
    first = inbox("ingest", "--execute", stdin=event)
    assert first["accepted_count"] == 1 and first["write_performed"] is True
    replay = inbox("ingest", "--execute", stdin=event)
    assert replay["duplicate_count"] == 1 and replay["write_performed"] is False
    assert [item["message_id"] for item in inbox("drain")["items"]] == [event_id]
    original = stored.read_bytes()

    reply_args = ("--message-id", event_id, "--text", "Reviewed the example.")
    preview = inbox("reply", *reply_args)
    assert preview["placement"] == "source_thread"
    assert preview["status"] == "preview_ready"
    assert preview["extension_activation"]["required_permissions"] == ["lark.reply.send"]
    assert preview["provider_preview_performed"] is False
    assert preview["external_write_performed"] is False
    assert stored.read_bytes() == original

    run("extension", "disable", "loopx-lark", "--execute")
    assert "disabled" in inbox("reply", *reply_args, expected=1)["error"]
    run("extension", "enable", "loopx-lark", "--execute")
    assert inbox("reply", *reply_args) == preview


def test_installed_core_distinguishes_entry_commands_from_provider_readiness(core_python, tmp_path):
    catalog = json.loads(_run(core_python, ["capability", "list", "--format", "json"], tmp_path).stdout)
    records = {item["id"]: item for item in catalog["capabilities"]}
    detail = json.loads(_run(core_python, ["capability", "show", "decision-context", "--format", "json"],
                             tmp_path).stdout)["capability"]
    for item in (records["decision-context"], detail):
        assert item["provider_state"]["ready"] is True
        assert item["entry_command_unavailable_reason"] == "not_installed"
        assert "ordinary LoopX installation" in item["next_real_step"]
    args = shlex.split(detail["entry_command"])[1:]
    assert "standalone core" in _run(core_python, args, tmp_path, expected=2).stderr
    material = json.loads(_run(core_python, ["capability", "show", "material-lifecycle", "--format", "json"],
                               tmp_path).stdout)["capability"]
    assert material["provider_id"] == "loopx-capability-material-lifecycle"
    assert material["provider_state"] == {"declared": True, "installed": False, "enabled": False, "ready": False}
    assert "loopx-capability-material-lifecycle" in material["next_real_step"]
    assert "loopx-capability-material-lifecycle" in _run(
        core_python, shlex.split(material["entry_command"])[1:], tmp_path, expected=2,
    ).stderr
    for name in ("performance-diagnosis", "repository-change-window", "public-safe-outbound"):
        assert "entry_command_unavailable_reason" not in records[name]
    assert not list(tmp_path.iterdir())


def test_installed_core_lists_benchmark_as_unavailable(core_python, tmp_path):
    catalog = json.loads(_run(core_python, ["capability", "list", "--format", "json"], tmp_path,
                             environment={"PATH": str(tmp_path)}).stdout)
    records = {record["id"]: record for record in catalog["capabilities"]}
    detail = json.loads(_run(core_python, ["capability", "show", "benchmark-toolkit", "--format", "json"],
                            tmp_path).stdout)["capability"]
    unavailable = {"declared": True, "installed": False, "enabled": False, "ready": False}
    assert records["decision-context"]["provider_state"]["ready"] is True
    for record in (records["benchmark-toolkit"], detail):
        assert record["provider_id"] == "loopx-capability-benchmark-toolkit"
        assert record["provider_state"] == unavailable
        assert "ordinary LoopX installation" in record["next_real_step"]
    provider = next(provider for provider in catalog["providers"]
                    if provider["id"] == "loopx-capability-benchmark-toolkit")
    assert {key: provider[key] for key in unavailable} == unavailable
    refusal = _run(core_python, ["benchmark", "--help"], tmp_path, expected=2)
    assert "unavailable in the standalone core" in refusal.stderr
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("host_surface", ("shell", "traex-cli"))
def test_installed_core_guided_start_identity_and_readback(core_python, tmp_path, monkeypatch, host_surface):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    if host_surface == "traex-cli":
        monkeypatch.setenv("TRAECLI_THREAD_ID", "core-session")
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    project.mkdir()
    prefix = ["--runtime-root", str(runtime), "--format", "json"]
    objective = 'Produce an inventory report; preserve "quoted" source names and 总计.'
    start = [*prefix, "start-goal", "--guided", "--project", str(project),
             "--goal-id", GOAL, "--host-surface", host_surface, "--goal-text", objective]

    def command(*arguments, expected=0):
        return json.loads(_run(core_python, list(arguments), project, expected=expected).stdout)

    preview = command(*start)
    assert preview["goal_text"] == objective
    assert preview["guided_transaction"]["writes_now"] is False
    assert preview["guided_transaction"]["spends_quota_now"] is False
    assert preview["recommended_next_step"]["identity_selection_gate"]["default_action"] == "register_fresh_agent"
    assert not list(project.iterdir()) and not runtime.exists()
    # These are the real bootstrap and identity owners advertised by the
    # preview, running from the standalone wheel with the full facade absent.
    created = command(*prefix, "bootstrap", "--project", str(project), "--goal-id", GOAL,
                      "--objective", objective, "--write-scope", "docs/**")
    assert created["storage_selection"]["provider"] == "sqlite"
    assert created["global_sync"]["ok"] is True
    registered = command(*prefix, "register-agent", "--goal-id", GOAL,
                         "--agent-id", AGENT, "--require-new", "--execute")
    assert registered["registration_readback"]["verified"] is True
    assert registered["global_sync"]["ok"] is True
    collision = command(*prefix, "register-agent", "--goal-id", GOAL,
                        "--agent-id", AGENT, "--require-new", "--execute", expected=1)
    assert collision["ok"] is False and collision["written"] is False
    binding = command(*prefix, "bind-agent-thread", "--goal-id", GOAL,
                      "--agent-id", AGENT, "--thread-id", "core-session", "--host-surface", host_surface, "--execute")
    assert binding["global_sync"]["ok"] is True
    assert binding["registration_readback"]["verified"] is True
    resumed = command(*start) if host_surface == "traex-cli" else command(*start, "--thread-id", "core-session")
    assert resumed["agent_id"] == AGENT
    assert resumed["project_connection"]["goal_found"] is True
    assert "identity_selection_gate" not in resumed["guided_transaction"]
    assert resumed["goal_text"] == objective
    assert resumed["thread_id"] == "core-session"
    pack = command(*prefix, "bootstrap-command-pack", "--project", str(project),
                   "--goal-id", GOAL, "--agent-id", AGENT, "--host-surface", host_surface, "--goal-text", objective)
    assert pack["goal_start_contract"]["goal_text"] == objective
    assert pack["goal_start_contract"]["explicit_invocation_confirms_project_local_state_writes"] is True


@pytest.mark.parametrize("explicit_route", [False, True])
def test_installed_core_generated_commands_keep_their_distribution(
    core_python, tmp_path, monkeypatch, explicit_route,
):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    project.mkdir()
    prefix = ["--runtime-root", str(runtime), "--format", "json"]
    environment = {"TRAECLI_THREAD_ID": "core-session"}

    def command(*arguments):
        return json.loads(_run(core_python, list(arguments), project,
                               environment=environment).stdout)

    command(*prefix, "bootstrap", "--project", str(project), "--goal-id", GOAL,
            "--objective", "Verify the inventory report.", "--write-scope", "docs/**")
    command(*prefix, "register-agent", "--goal-id", GOAL,
            "--agent-id", AGENT, "--require-new", "--execute")
    command(*prefix, "bind-agent-thread", "--goal-id", GOAL, "--agent-id", AGENT,
            "--thread-id", "core-session", "--host-surface", "traex-cli", "--execute")
    route = ["--cli-bin", "loopx"] if explicit_route else []
    pack = command(*prefix, *route, "bootstrap-command-pack", "--project", str(project),
                   "--goal-id", GOAL, "--host-surface", "traex-cli")
    assert pack["agent_id"] == AGENT
    # Execute the complete returned command, rather than discarding its
    # executable and replaying only the arguments through the test's Python.
    arguments = shlex.split(pack["host_loop_activation"]["activation_input_command"])
    if os.name == "nt" and arguments[0] == "&":
        arguments = arguments[1:]
    foreign = tmp_path / "foreign" / "loopx"
    foreign.mkdir(parents=True)
    (foreign / "__init__.py").write_text("", encoding="utf-8")
    (foreign / "entrypoint.py").write_text(
        "from pathlib import Path\n"
        "Path('foreign-cli-used').write_text('foreign package', encoding='utf-8')\n"
        "def main(argv=None): return 91\n",
        encoding="utf-8",
    )
    inherited = _environment(core_python, environment)
    inherited["PYTHONPATH"] = str(foreign.parent)
    result = subprocess.run(arguments, cwd=project, env=inherited,
                            capture_output=True, text=True, timeout=45)
    marker = project / "foreign-cli-used"
    if explicit_route:
        assert result.returncode == 91 and marker.exists(), (result.stdout, result.stderr)
    else:
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert not marker.exists()
        payload = json.loads(result.stdout)
        assert payload["ok"] and payload["goal_id"] == GOAL and payload["agent_id"] == AGENT
        doctor_command = shlex.split(pack["commands"]["doctor"])
        if os.name == "nt" and doctor_command[0] == "&":
            doctor_command = doctor_command[1:]
        diagnosed = subprocess.run(
            [*doctor_command, "--installation-only", "--deep", "--format", "json"],
            cwd=project, env=inherited, capture_output=True, text=True, timeout=90,
        )
        assert diagnosed.returncode == 0, (diagnosed.stdout, diagnosed.stderr)
        assert json.loads(diagnosed.stdout)["ok"]
        assert not marker.exists()


@pytest.mark.parametrize("route", ["help", "preview", "catalog"])
def test_installed_core_start_metadata_defers_issue_fix_execution(core_python, tmp_path, route):
    arguments = ["start-goal", "--help"] if route == "help" else [
        "--runtime-root", str(tmp_path / "runtime"), "--format", "json",
        "start-goal", "--guided", "--project", str(tmp_path / "project"),
        "--goal-id", GOAL, "--host-surface", "shell", "--goal-text", "Verify the complete report."]
    script = '''import json,sys
if sys.argv[2]=='catalog':
 from loopx.capabilities.issue_fix.catalog_entry import ISSUE_FIX_CATALOG_ENTRY
 assert ISSUE_FIX_CATALOG_ENTRY['default_enabled'] is False
else:
 from loopx.entrypoint import main
 try:code=main(json.loads(sys.argv[1]))
 except SystemExit as error:code=error.code
 assert code==0
for name in ('workflow_plan','candidate_preflight','acceptance_loop','metadata_preview','repository_context'):
 assert 'loopx.capabilities.issue_fix.'+name not in sys.modules,name
'''
    result = subprocess.run([core_python, "-I", "-c", script, json.dumps(arguments), route],
        cwd=tmp_path, env=_environment(core_python), capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("arguments", [
    ["capability", "--help"],
    ["capability", "list", "--format", "json"],
    ["capability", "show", "benchmark-toolkit", "--format", "json"],
    ["capability", "show", "issue-fix", "--format", "json"],
])
def test_installed_core_discovers_capabilities_without_benchmark_execution(core_python, tmp_path, arguments):
    from tests.capabilities.test_benchmark_toolkit_loading import DISCOVERY_SCRIPT

    result = subprocess.run([core_python, "-I", "-c", DISCOVERY_SCRIPT,
        json.dumps(["--registry", str(tmp_path / "registry.json"),
                    "--runtime-root", str(tmp_path / "runtime"), *arguments])],
        cwd=tmp_path, env=_environment(core_python, {"PATH": ""}),
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)
    if arguments[-1] == "json":
        assert json.loads(result.stdout)["ok"] is True
    assert not list(tmp_path.iterdir())


def test_installed_core_applies_only_the_previewed_machine_configuration(core_python, tmp_path):
    registry, runtime = tmp_path / "registry.json", tmp_path / "runtime"
    base = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "machine-config"]
    catalog = json.loads(_run(core_python, [*base, "describe"], tmp_path).stdout)
    context = next(item for item in catalog["namespaces"] if item["namespace"] == "context_delivery")
    assert "context_delivery_machine_defaults_v1" in context["schema_versions"]

    settings = tmp_path / "context.json"
    policy = {"schema_version": "context_delivery_machine_defaults_v1", "mode": "off", "delta_delivery": "auto"}
    settings.write_text(json.dumps(policy), encoding="utf-8")
    arguments = ["--namespace", "context_delivery", "--config-json", str(settings)]
    preview = json.loads(_run(core_python, [*base, "preview", *arguments], tmp_path).stdout)
    stored = runtime / "machine/configuration.json"
    assert not stored.exists() and not registry.exists()

    apply = [*base, "apply", *arguments, "--expected-plan-revision", preview["plan_revision"], "--execute"]
    applied = json.loads(_run(core_python, apply, tmp_path).stdout)
    assert applied["readback_verified"] is True
    before = stored.read_bytes()
    assert json.loads(before)["namespaces"]["context_delivery"] == policy

    settings.write_text(json.dumps({**policy, "delta_delivery": "off"}), encoding="utf-8")
    refused = json.loads(_run(core_python, apply, tmp_path, expected=2).stdout)
    assert refused["ok"] is False
    assert stored.read_bytes() == before and not registry.exists()


def test_installed_core_catalog_entries_have_executable_parsers(core_python, tmp_path):
    reference = json.loads(_run(core_python, ["commands", "--format", "json"], tmp_path).stdout)
    for group in reference["groups"]:
        for entry in group["commands"]:
            for command in re.split(r" / (?=loopx )", entry["command"]):
                tokens = shlex.split(command)[1:]
                prefix = []
                for token in tokens:
                    if token.startswith(("-", "<")):
                        break
                    prefix.append(token)
                _run(core_python, [*prefix, "--help"], tmp_path)


def test_installed_core_agent_onboard_lists_types_and_previews_setup(core_python, tmp_path, tmp_path_factory):
    from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime

    project = tmp_path / "project"
    project.mkdir()
    command = ["--runtime-root", str(tmp_path / "runtime"), "--format", "json", "agent-onboard"]

    catalogue = json.loads(_run(core_python, [*command, "--list-agent-types"], project).stdout)
    assert "claude-code" in {entry["agent_type"] for entry in catalogue["canonical_agent_types"]}

    with managed_module_sqlite_runtime(tmp_path_factory, "core-agent-onboard-effect"):
        setup = json.loads(_run(core_python, [
            *command, "--project", str(project), "--agent-type", "claude-code",
        ], project).stdout)
    assert setup["ok"] is True
    assert setup["agent_type"] == "claude-code"
    assert not (project / ".loopx" / "registry.json").exists()


def test_installed_core_delivers_workflow_skills_without_node(core_python, tmp_path, without_node):
    from loopx.skill_install_readback import (
        PACKAGED_HOST_SKILL_IDS,
        REQUIRED_HOST_SKILL_IDS,
        SKILL_INSTALL_READBACK_FILENAME,
    )

    skills = tmp_path / "host skills"
    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    arguments = [
        "--registry", str(registry), "--runtime-root", str(runtime),
        "workflow-skills", "--skills-dir", str(skills), "--format", "json",
    ]

    def workflow(*options):
        result = _run(core_python, [*arguments, *options], tmp_path, environment=without_node)
        return json.loads(result.stdout)

    preview = workflow("--install", "--dry-run")
    assert preview["source"]["kind"] == "python_distribution"
    assert preview["operation"] == "inspect"
    assert not skills.exists()

    installed = workflow("--install")
    assert installed["after"]["ready"]
    assert set(installed["installed"]) == set(PACKAGED_HOST_SKILL_IDS)
    assert (skills / "loopx-self-repair/scripts/lexical_retrieval.py").is_file()
    manifest = json.loads((skills / SKILL_INSTALL_READBACK_FILENAME).read_text(encoding="utf-8"))
    assert manifest["loopx_version"] == installed["source"]["distribution_version"]
    repeated = workflow("--install")
    assert set(repeated["installed"].values()) == {"unchanged"}
    assert repeated["entry"]["status"] == "unchanged"

    removed = workflow("--uninstall")
    assert set(removed["result"]["removed"]) == set(REQUIRED_HOST_SKILL_IDS)
    assert not (skills / SKILL_INSTALL_READBACK_FILENAME).exists()
    assert not registry.exists() and not runtime.exists()


def test_installed_core_reports_optional_turn_recall(core_python, tmp_path):
    detail = _run(core_python, ["capability", "show", "agent-turn-recall", "--format", "json"], tmp_path)
    record = json.loads(detail.stdout)["capability"]
    assert record["provider_id"] == "loopx"
    assert record["default_enabled"] is False
    assert record["provider_state"] == {"declared": True, "installed": False, "enabled": False, "ready": False}
    assert "loopx-capability-agent-turn-recall" in record["next_real_step"]
    refusal = _run(core_python, ["agent-turn-recall", "--help"], tmp_path, expected=2)
    assert "unavailable in the standalone core" in refusal.stderr
    assert "loopx-capability-agent-turn-recall" in refusal.stderr
    assert not list(tmp_path.iterdir())


def test_installed_core_deep_doctor_verifies_distribution_ownership(core_python, tmp_path, monkeypatch):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    console = Path(core_python).parent / ("loopx.exe" if os.name == "nt" else "loopx")
    arguments = ["doctor", "--installation-only", "--deep", "--format", "json"]
    result = subprocess.run([str(console), *arguments], cwd=tmp_path,
        env=_environment(core_python), capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    paths = payload["release_candidate"]["representative_cli"]["package_paths"]
    assert "loopx/cli.py" not in paths["required"]
    assert "loopx/cli_runtime.py" in paths["required"]
    # An executable copied outside this distribution's RECORD must still fail.
    copied = tmp_path / console.name
    shutil.copy2(console, copied)
    rejected = subprocess.run([str(copied), *arguments], cwd=tmp_path,
        env=_environment(core_python), capture_output=True, text=True, timeout=90)
    assert rejected.returncode == 1, (rejected.stdout, rejected.stderr)
    checks = {check["id"]: check for check in json.loads(rejected.stdout)["checks"]}
    assert checks["command_package_same_distribution"]["ok"] is False


def test_installed_core_deep_doctor_rejects_missing_runtime_file(core_python, tmp_path, monkeypatch):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    probe = subprocess.run([core_python, "-I", "-c",
        "from pathlib import Path;import loopx;print(Path(loopx.__file__).parent/'history.py')"],
        capture_output=True, text=True, check=True)
    original = Path(probe.stdout.strip())
    backup = original.with_suffix(".py.core-test-backup")
    original.rename(backup)
    try:
        console = Path(core_python).parent / ("loopx.exe" if os.name == "nt" else "loopx")
        result = subprocess.run([str(console), "doctor", "--installation-only", "--deep", "--format", "json"],
            cwd=tmp_path, env=_environment(core_python), capture_output=True, text=True, timeout=90)
        assert result.returncode == 1, (result.stdout, result.stderr)
        checks = {check["id"]: check for check in json.loads(result.stdout)["checks"]}
        assert checks["representative_cli_imports"]["ok"] is False
        assert checks["representative_distribution_paths"]["ok"] is False
    finally:
        backup.rename(original)


@pytest.mark.parametrize("damage", ["missing_module", "redirected_module", "missing_console", "missing_console_file"])
def test_installed_core_module_doctor_requires_recorded_entrypoints(core_python, tmp_path, monkeypatch, damage):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    probe = subprocess.run([core_python, "-I", "-c",
        "from importlib.metadata import distribution;"
        "print(next(str(p.locate()) for p in distribution('loopx-core').files "
        "if str(p).endswith('.dist-info/RECORD')))"],
        capture_output=True, text=True, check=True)
    record = Path(probe.stdout.strip())
    original = record.read_bytes()
    rows = list(csv.reader(original.decode("utf-8").splitlines()))
    changed = []
    for row in rows:
        if damage == "missing_console" and Path(row[0]).name.lower() in {"loopx", "loopx.exe", "loopx-script.py"}:
            continue
        if row[0] == "loopx/entrypoint.py" and damage in {"missing_module", "redirected_module"}:
            if damage == "missing_module":
                continue
            row[0] = "loopx/unrecorded-entrypoint.py"
        changed.append(row)
    try:
        console = Path(core_python).parent / ("loopx.exe" if os.name == "nt" else "loopx")
        backup = console.with_suffix(".core-test-backup")
        if damage == "missing_console_file":
            console.rename(backup)
        with record.open("w", encoding="utf-8", newline="") as stream:
            csv.writer(stream).writerows(changed)
        result = subprocess.run(
            [core_python, "-I", "-m", "loopx.entrypoint", "doctor", "--installation-only", "--deep", "--format", "json"],
            cwd=tmp_path, env=_environment(core_python), capture_output=True, text=True, timeout=90,
        )
        assert result.returncode == 1, (result.stdout, result.stderr)
        checks = {check["id"]: check for check in json.loads(result.stdout)["checks"]}
        assert checks["command_package_same_distribution"]["ok"] is False
    finally:
        record.write_bytes(original)
        if damage == "missing_console_file" and backup.exists():
            backup.rename(console)


@pytest.fixture(params=["sqlite", "file"])
def task(tmp_path, monkeypatch, core_python, request):
    return _prepare_task(tmp_path, monkeypatch, core_python, provider=request.param, claim=True)


def _prepare_task(tmp_path, monkeypatch, core_python, *, provider, claim,
                  task_text="Produce and independently validate squares.json."):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    project.mkdir()
    registry = project / ".loopx/registry.json"
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    if provider == "file":
        # Configure the existing installed owner before creating synthetic
        # state; never migrate or edit a live Goal for qualification.
        setup = '''import json,sys
from pathlib import Path
from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
from loopx.capabilities.machine_configuration.contract import MACHINE_CONFIGURATION_SCHEMA
from loopx.capabilities.machine_configuration.store import configure_machine_configuration
configuration={'schema_version':MACHINE_CONFIGURATION_SCHEMA,'namespaces':{'goal_storage':{
'schema_version':'loopx_goal_storage_defaults_v1','new_goal_provider':'file',
'canonical_creation':True,'new_goal_handoff_mode':'hard_lease'}}}
arguments={'runtime_root':Path(sys.argv[1]),'configuration':configuration,
'registry':build_builtin_machine_configuration_registry()}
preview=configure_machine_configuration(**arguments)
result=configure_machine_configuration(**arguments,execute=True,expected_plan_revision=preview['plan_revision'])
assert result['readback_verified']
'''
        configured = subprocess.run([core_python, "-I", "-c", setup, str(runtime)], cwd=project,
            env=_environment(core_python), capture_output=True, text=True, timeout=45)
        assert configured.returncode == 0, configured.stderr

    def command(*arguments):
        return json.loads(_run(core_python, [*prefix, *arguments], project).stdout)

    created = command("connect", "--project", str(project), "--goal-id", GOAL,
        "--objective", "Produce and independently check squared integers zero through seven.",
        "--write-scope", "docs/**", "--no-global-sync")
    assert created["storage_selection"]["provider"] == provider
    assert created["storage_selection"]["handoff_mode"] == "hard_lease"
    command("configure-goal", "--goal-id", GOAL, "--registered-agent", AGENT,
        "--quota-compute", "1", "--execute")
    added = command("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
        "--text", task_text, "--priority", "P1",
        "--task-class", "advancement_task", "--action-kind", "validate",
        "--operation-id", "core-create-task")
    if claim:
        command("todo", "claim", "--goal-id", GOAL, "--todo-id", added["todo_id"],
            "--agent-id", AGENT, "--claimed-by", AGENT, "--claim-operation-id", "core-new-task")
    workspace = project / "docs/isolated-work"
    workspace.mkdir(parents=True)
    arguments = ["--registry", str(registry), "--runtime-root", str(runtime),
        "--format", "json", "turn", "run-once", "--host", "generic-cli",
        "--goal-id", GOAL, "--agent-id", AGENT, "--project", str(workspace),
        "--execution-mode", "isolated-headless",
        "--host-adapter-request-schema", "loopx_turn_host_request_v1",
        "--host-adapter-command-json", json.dumps([core_python, "-I", "-c", HOST_SOURCE]),
        "--validation-command-json", json.dumps([core_python, "-I", "-c", VALIDATOR_SOURCE]),
        "--no-global-sync", "--execute"]
    return workspace, runtime, registry, arguments


def test_installed_core_registered_status_and_quota_report_missing_node(
    core_python, tmp_path, monkeypatch, without_node,
):
    workspace, runtime, registry, _ = _prepare_task(
        tmp_path, monkeypatch, core_python, provider="sqlite", claim=False,
    )
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    status = json.loads(_run(
        core_python, [*prefix, "status"], workspace, environment=without_node, expected=1,
    ).stdout)
    assert status["diagnostic_code"] == "node_unavailable"
    assert "projection_envelope" not in status

    quota = json.loads(_run(
        core_python, [*prefix, "quota", "should-run", "--goal-id", GOAL, "--agent-id", AGENT],
        workspace, environment=without_node, expected=1,
    ).stdout)
    assert quota["should_run"] is False
    assert quota["diagnostic_code"] == "node_unavailable"


def _spends(runtime):
    index = runtime / "goals" / GOAL / "runs/index.jsonl"
    return sum(json.loads(line).get("classification") == "quota_slot_spent"
               for line in index.read_text().splitlines()) if index.exists() else 0


def test_installed_core_inspects_goal_capabilities_without_writes(core_python, task):
    workspace, runtime, registry, _ = task
    arguments = [
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "capability", "inspect", "--goal-id", GOAL,
    ]
    before = registry.read_bytes(), _spends(runtime)

    observed = json.loads(_run(core_python, arguments, workspace).stdout)
    assert observed["schema_version"] == "loopx_goal_capability_inspection_v0"
    assert observed["read_only"] is True
    assert observed["configuration"]["goal_id"] == GOAL
    assert observed["agent_context_status"] == "not_requested"
    assert observed["agent_context"] is None

    invalid = json.loads(_run(
        core_python, [*arguments, "--phase", "before_plan"], workspace, expected=2,
    ).stdout)
    assert invalid == {"ok": False, "read_only": True, "error": "--agent-id and --phase must be provided together"}
    assert (registry.read_bytes(), _spends(runtime)) == before


def test_installed_core_ordinary_turn_defers_explore_evaluation(core_python, task, tmp_path, monkeypatch):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    workspace, runtime, _registry, arguments = task
    original_command = _command

    def command(python, arguments):
        argv = original_command(python, arguments)
        if "run-once" in arguments:
            argv[3] = argv[3].replace("raise SystemExit(code)",
                "assert 'loopx.capabilities.context_strategy.turn_hooks' not in sys.modules;raise SystemExit(code)")
        return argv

    monkeypatch.setitem(globals(), "_command", command)
    isolated = tmp_path / "loads"
    isolated.mkdir()
    isolate_sqlite_runtime(isolated, monkeypatch)
    trace, observer = isolated / "modules.txt", isolated / "observe.mjs"
    observer.write_text("""import {appendFileSync} from "node:fs";
import {registerHooks} from "node:module";
const tracked = new Set(["turn_envelope.ts", "yardstick_decision.ts", "explore_result_writeback.ts",
  "explore_turn_context.ts", "explore_measurements.ts"]);
registerHooks({load(url, context, next) {
  const name = url.split("/").at(-1);
  if (tracked.has(name)) appendFileSync(process.env.LOOPX_TEST_MODULE_TRACE, name + "\\n");
  return next(url, context);
}});
""", encoding="utf-8")
    monkeypatch.setenv("LOOPX_TEST_MODULE_TRACE", str(trace))
    monkeypatch.setenv("NODE_OPTIONS", f"{os.environ['NODE_OPTIONS']} --import={observer.as_uri()}")
    result = json.loads(_run(core_python, arguments, workspace).stdout)
    key = _assert_committed(core_python, workspace, runtime, result)
    replay = json.loads(_run(core_python, [*arguments, "--resume-turn-key", key], workspace).stdout)
    assert replay["resume_turn_key"] == key
    assert not any(replay["effects"][name] for name in ("host_invoked", "state_written", "quota_spent"))
    assert set(trace.read_text(encoding="utf-8").splitlines()) == {"turn_envelope.ts"}


def test_installed_core_goal_lifecycle_preserves_work_and_resumes_execution(core_python, task):
    workspace, runtime, registry, arguments = task
    host_started = workspace / "lifecycle-host-started"
    host_script = workspace / "lifecycle-host.py"
    host_script.write_text(
        "import pathlib\npathlib.Path('lifecycle-host-started').write_text('started')\n" + HOST_SOURCE,
    )
    arguments = list(arguments)
    arguments[arguments.index("--host-adapter-command-json") + 1] = json.dumps(
        [core_python, "-I", str(host_script)],
    )
    todo_argv = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "todo", "list", "--goal-id", GOAL]
    original_todo = json.loads(_run(core_python, todo_argv, workspace).stdout)["todos"][0]
    todo_id = original_todo["todo_id"]
    lease_argv = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "task-lease", "inspect", "--goal-id", GOAL, "--todo-id", todo_id]
    original_lease = json.loads(_run(core_python, lease_argv, workspace).stdout)["lease"]
    global_registry = runtime / "registry.global.json"
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "goal-lifecycle", "--goal-id", GOAL]
    for operation, state in (("stop", "stopped"), ("resume", "active")):
        before = (registry.read_bytes(), global_registry.read_bytes())
        preview = json.loads(_run(core_python, [*prefix, "--operation", operation], workspace).stdout)
        assert preview["dry_run"] and not preview["written"]
        assert (registry.read_bytes(), global_registry.read_bytes()) == before
        refused = json.loads(_run(core_python, [*prefix, "--operation", operation,
            "--execute"], workspace, expected=1).stdout)
        assert refused["written"] is False
        stale = json.loads(_run(core_python, [*prefix, "--operation", operation,
            "--actor-kind", "owner", "--expected-state-fingerprint", "0" * 64,
            "--execute"], workspace, expected=1).stdout)
        assert stale["error_kind"] == "goal_action_stale" and stale["written"] is False
        assert (registry.read_bytes(), global_registry.read_bytes()) == before
        result = json.loads(_run(core_python, [*prefix, "--operation", operation,
            "--actor-kind", "owner", "--expected-state-fingerprint", preview["observed_state_fingerprint"],
            "--execute"], workspace).stdout)
        assert result["written"] and result["readback"]["verified"]
        for path in (registry, global_registry):
            goal = next(goal for goal in json.loads(path.read_text())["goals"] if goal["id"] == GOAL)
            assert goal["activation"]["state"] == state
        assert json.loads(_run(core_python, todo_argv, workspace).stdout)["todos"][0] == original_todo
        assert json.loads(_run(core_python, lease_argv, workspace).stdout)["lease"] == original_lease
        if state == "stopped":
            blocked = json.loads(_run(core_python, arguments, workspace, expected=1).stdout)
            assert blocked["ok"] is False, blocked
            # An entered executor preserves uncertainty in its error response.
            # Independent fixture observations below establish actual effects.
            for effect in ("host_invoked", "state_written", "quota_spent"):
                value = blocked["effects"][effect]
                assert value is False or value is None, blocked
        assert _spends(runtime) == 0
        assert not host_started.exists()
        assert not (workspace / "host-invocations").exists()
        assert not (workspace / "squares.json").exists()
    result = json.loads(_run(core_python, arguments, workspace).stdout)
    key = _assert_committed(core_python, workspace, runtime, result)
    assert host_started.read_text() == "started"
    replay = json.loads(_run(core_python, [*arguments, "--resume-turn-key", key], workspace).stdout)
    _assert_committed(core_python, workspace, runtime, replay)
    assert replay["effects"]["host_invoked"] is False
    assert replay["effects"]["state_written"] is False
    assert replay["effects"]["quota_spent"] is False


@pytest.mark.parametrize("operation", ["stop", "resume"])
@pytest.mark.parametrize("actor", ["owner", "controller"])
def test_installed_core_goal_lifecycle_respects_outer_controller(core_python, task, operation, actor):
    workspace, runtime, registry, arguments = task
    before = (registry.read_bytes(), (runtime / "registry.global.json").read_bytes())
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "goal-lifecycle", "--goal-id", GOAL, "--operation", operation, "--actor-kind", actor]
    environment = {"LOOPX_KUNLUNCODE_OUTER_CONTROLLER": "1", "LOOPX_KUNLUNCODE_OUTER_GOAL_ID": GOAL}
    preview = json.loads(_run(core_python, prefix, workspace, environment=environment).stdout)
    assert preview["written"] is False
    blocked = _run(core_python, [*prefix, "--execute"], workspace, environment=environment, expected=2)
    assert blocked.stdout == ""
    assert json.loads(blocked.stderr)["error_code"] == "kunluncode_outer_controller_write_owned"
    assert (registry.read_bytes(), (runtime / "registry.global.json").read_bytes()) == before
    assert _spends(runtime) == 0 and not (workspace / "host-invocations").exists()


def _run_installed_turn_memory(core_python, task):
    from tests.capabilities.test_turn_memory_capability import _consent, _install

    workspace, root, registry, arguments = task
    # Seed identical local grants and a standalone JSON executable in both
    # environments. The isolated CLI must never import the checkout.
    log = _install(root)
    _consent(root, GOAL, AGENT, capture=["managed_turn"])
    prefix = ["--registry", str(registry), "--runtime-root", str(root), "--format", "json"]
    record = json.loads(_run(core_python, [*prefix, "capability", "show", "turn-memory"], workspace).stdout)
    result = json.loads(_run(core_python, arguments, workspace).stdout)
    _assert_committed(core_python, workspace, root, result)
    sync = result["post_settlement"]["results"]["turn-memory.settlement"]
    return record["capability"]["provider_state"]["ready"], sync, log


def test_installed_core_reports_optional_turn_recall_for_bound_memory(core_python, task):
    ready, sync, log = _run_installed_turn_memory(core_python, task)
    assert ready is False
    assert sync["status"] == "runtime_unavailable" and sync["external_writes_performed"] is False
    assert not log.exists()


@pytest.mark.parametrize("ingest", [False, True])
def test_installed_core_completes_turn_with_configured_optional_recall(core_python, task, ingest):
    from tests.control_plane.reward_memory_host_fixture import enable_live_memory

    workspace, runtime, registry, arguments = task
    enable_live_memory(registry, ingest=ingest)
    host_index = arguments.index("--host-adapter-command-json") + 1
    host = workspace / "recall-host.py"
    host.write_text(HOST_SOURCE.replace(
        "request=json.load(sys.stdin)\n", """request=json.load(sys.stdin)
pathlib.Path('recall-readback.json').write_text(json.dumps(request.get('reward_memory_recall')))
""",
    ))
    arguments[host_index] = json.dumps([core_python, "-I", str(host)])
    execution = subprocess.run([core_python, "-I", "-m", "loopx.entrypoint", *arguments],
        cwd=workspace, env=_environment(core_python), capture_output=True, text=True, timeout=90)
    assert execution.returncode == 0, (execution.stdout, execution.stderr)
    _assert_committed(core_python, workspace, runtime, json.loads(execution.stdout))
    recall = json.loads((workspace / "recall-readback.json").read_text())
    assert recall["status"] == "runtime_unavailable"
    assert recall["reason_code"] == "automatic_recall_not_installed"
    assert recall["provider_call_count"] == 0 and recall["context"] is None
    assert recall["experiment"]["automatic_ingest"] is ingest
    assert ("outcome_ingest_reconciliation" in recall) is ingest


def _assert_committed(core_python, workspace, runtime, result):
    assert result["status"] == "committed", result
    assert result["validation"]["status"] == "passed"
    assert _spends(runtime) == 1
    assert json.loads((workspace / "squares.json").read_text()) == [0, 1, 4, 9, 16, 25, 36, 49]
    assert (workspace / "host-invocations").read_text().splitlines() == ["called"]
    journals = [p for p in (runtime / "goals" / GOAL / "turns").glob("*.json")
                if not p.name.endswith(".lock.holder.json")]
    assert len(journals) == 1
    journal = json.loads(journals[0].read_text())
    assert journal["status"] == "committed"
    contract = journal["plan"]["work_contract"]
    readback = json.loads(_run(core_python, ["--registry", contract["registry"],
        "--runtime-root", str(runtime), "--format", "json", "todo", "list", "--goal-id", GOAL,
        "--todo-id", contract["selected_todo"]["todo_id"]], workspace).stdout)
    assert readback["todo"]["status"] == "done"
    return result["resume_turn_key"]


@pytest.mark.parametrize("provider", ["sqlite", "file"])
def test_installed_core_prepares_generic_cli_first_turn(core_python, tmp_path, monkeypatch, provider):
    workspace, runtime, registry, arguments = _prepare_task(
        tmp_path, monkeypatch, core_python, provider=provider, claim=False,
    )
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    cadence = [*prefix, "automation-cadence", "--goal-id", GOAL, "--agent-id", AGENT]
    configure = [*cadence, "--min-interval-minutes", "1440", "--expected-revision", "0",
                 "--owner-reference", "fixture-owner", "--execute"]
    configured = json.loads(_run(core_python, configure, workspace).stdout)
    assert configured["ok"] and configured["written"] and configured["min_interval_minutes"] == 1440
    stale = json.loads(_run(core_python, configure, workspace, expected=1).stdout)
    assert not stale["ok"]
    reread = json.loads(_run(core_python, cadence, workspace).stdout)
    assert reread["configuration_revision"] == configured["configuration_revision"]
    assert reread["min_interval_minutes"] == 1440

    before = json.loads(_run(core_python, [*prefix, "quota", "should-run", "--goal-id", GOAL,
        "--agent-id", AGENT, "--context-delivery", "off"], workspace).stdout)
    preparation = before["execution_preparation"]
    assert preparation["state"] == "claim_required" and preparation["reason_code"] == "task_lease_missing"
    lease_args = [*prefix, "task-lease", "inspect", "--goal-id", GOAL, "--todo-id", preparation["todo_id"]]

    refused = json.loads(_run(core_python, [*arguments, "--host-adapter-command-json", "[]"],
                              workspace, expected=1).stdout)
    assert not any(value is True for value in refused["effects"].values())
    assert json.loads(_run(core_python, lease_args, workspace).stdout)["active"] is False
    assert not (workspace / "host-invocations").exists() and _spends(runtime) == 0

    result = json.loads(_run(core_python, arguments, workspace).stdout)
    key = _assert_committed(core_python, workspace, runtime, result)
    assert result["admission"]["reason"] == "resumed_unstarted_reservation"
    replay = json.loads(_run(core_python, [*arguments, "--resume-turn-key", key], workspace).stdout)
    assert replay["replayed"] is True and all(value is False for value in replay["effects"].values())
    _assert_committed(core_python, workspace, runtime, replay)


@pytest.mark.parametrize("checkpoint", [None, "continue", "no_change"])
def test_installed_core_executes_checks_and_replays_once(core_python, task, checkpoint):
    workspace, runtime, registry, arguments = task
    if checkpoint is not None:
        vision = {
            "schema_version": "goal_vision_replan_contract_v0",
            "state": "active",
            "vision_patch": {"acceptance_summary": "Independently check squares and preserve exact replay."},
            "path_delta": {
                "schema_version": "goal_path_delta_v0", "outcome": checkpoint,
                "prior_assumption": "The requested squares still needed a result check.",
                "observed_reality": "The requested artifact is available for independent validation.",
                "retained": ["The original squares request and acceptance."],
                "evidence_refs": ["artifact:squares.json"],
            },
        }
        host_index = arguments.index("--host-adapter-command-json") + 1
        host_script = workspace / "checkpoint-host.py"
        host_script.write_text(HOST_SOURCE.replace(
            "'vision_unchanged_reason':'The requested squares remain the objective.'",
            f"'path_delta_mode':'unchanged','agent_vision_json':{json.dumps(vision)!r}",
        ))
        arguments[host_index] = json.dumps([core_python, "-I", str(host_script)])
    history = json.loads(_run(core_python, ["--registry", str(registry), "--runtime-root", str(runtime),
        "--format", "json", "history", "trajectory-hygiene", "--goal-id", GOAL], workspace).stdout)
    assert history["ok"] is True
    result = json.loads(_run(core_python, arguments, workspace).stdout)
    key = _assert_committed(core_python, workspace, runtime, result)
    resume = _resume_without_adapter(arguments, key, needs_validator=False)
    replay = json.loads(_run(core_python, resume, workspace).stdout)
    _assert_committed(core_python, workspace, runtime, replay)
    assert replay["effects"]["host_invoked"] is False
    assert replay["effects"]["state_written"] is False
    assert replay["effects"]["quota_spent"] is False
    inspected = json.loads(_run(core_python, ["--registry", str(registry), "--runtime-root", str(runtime),
        "--format", "json", "turn", "inspect-journal", "--goal-id", GOAL,
        "--agent-id", AGENT, "--turn-key", key], workspace).stdout)
    assert inspected["ok"] is True
    if checkpoint is not None:
        journal_path = runtime / "goals" / GOAL / "turns" / f"{key.removeprefix('sha256:')}.json"
        journal = json.loads(journal_path.read_text())
        assert journal["host_result"]["result_kind"] == "validated_completion"
        assert journal["host_result"]["agent_vision"]["path_delta"]["outcome"] == checkpoint


def test_installed_core_reports_the_update_owner_without_replacing_packages(
    core_python, tmp_path, without_node, monkeypatch,
):
    operation_root = tmp_path / "updates"
    monkeypatch.setenv("LOOPX_UPDATE_STATE_DIR", str(operation_root))
    registry, runtime = tmp_path / "registry.json", tmp_path / "runtime"
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def update(*args, expected=0):
        return json.loads(_run(
            core_python, [*route, *args], tmp_path, environment=without_node, expected=expected,
        ).stdout)

    checked = update("update", "check")
    assert checked["source_version_check"]["status"] == "delegated"
    assert checked["install_lifecycle"]["owner"] == "python_package_manager"
    assert checked["install_lifecycle"]["distribution_name"] == "loopx-core"
    assert checked["source"] == {"distribution": "loopx-core"}
    planned = update("update", "plan")
    assert not planned["plan"]["apply_supported"]
    assert planned["commands"]["apply"] is None
    assert planned["commands"]["owner_upgrade"] is None
    assert "separate environment" in planned["recommended_action"]
    for command in (("update", "apply", "--background"), ("upgrade",)):
        refused = update(*command, expected=1)
        assert refused["changes_applied"] is False
        assert not refused["plan"]["apply_supported"]
    assert "separate environment" in update("update", "--rollback", "previous", expected=1)["error"]
    assert update("update", "status")["status"] == "none"
    assert not registry.exists()
    assert not operation_root.exists()


@pytest.mark.skipif(os.name != "posix", reason="state archive verification requires POSIX")
@pytest.mark.parametrize("provider", ["sqlite", "file"])
def test_installed_core_backs_up_and_verifies_isolated_recovery(core_python, tmp_path, monkeypatch, provider):
    _, runtime, registry, _ = _prepare_task(tmp_path, monkeypatch, core_python, provider=provider, claim=False)
    project = registry.parent.parent
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def backup(*arguments, expected=0):
        return json.loads(_run(core_python, [*route, *arguments], tmp_path, expected=expected).stdout)

    snapshot = tmp_path / "configuration.json"
    export = ("configuration-backup", "export", "--goal-id", GOAL, "--output", str(snapshot))
    assert backup(*export)["written"] is False
    assert not snapshot.exists()
    assert backup(*export, "--execute")["written"] is True

    archives = tmp_path / "archives"
    capture = (
        "backup-state", "--project", str(project), "--output-dir", str(archives),
        "--current-project-only", "--no-automations", "--no-skills",
    )
    assert backup(*capture)["dry_run"] is True
    assert not archives.exists()
    saved = backup(*capture, "--execute")

    # Both recovery commands must work using only their exported artifacts.
    project.rename(tmp_path / "unavailable-project")
    runtime.rename(tmp_path / "unavailable-runtime")
    verified = backup("configuration-backup", "verify", "--input", str(snapshot))
    assert verified["goal_count"] == 1
    checkpoint = tmp_path / "checkpoint"
    restore = ("configuration-backup", "restore", "--input", str(snapshot), "--destination", str(checkpoint))
    rejected = backup(*restore, "--expected-sha256", "changed", "--execute", expected=1)
    assert rejected["error"] == "reviewed configuration backup digest changed"
    assert not checkpoint.exists()
    restored = backup(*restore, "--expected-sha256", verified["sha256"], "--execute")
    assert restored["readback_verified"] is True
    assert restored["activation_performed"] is False
    assert json.loads((checkpoint / "configuration-backup.json").read_bytes()) == json.loads(snapshot.read_bytes())

    destination = tmp_path / "inert"
    audit = backup(
        "backup-state", "verify", "--archive", saved["archive_path"], "--manifest", saved["manifest_path"],
        "--destination", str(destination), "--execute",
    )
    assert audit["status"] == "held"
    assert audit["workspace"] == {"isolation": "inert", "registered": False}
    assert audit["execution_authority_granted"] is False
    assert audit["activation_eligible"] is False
    [authority] = [row for row in audit["components"] if row["owner_kind"] == "coordination_authority"]
    assert authority["state"] == "readable"
    assert authority["facts"]["provider"] == provider
    assert authority["facts"]["todo_count"] == 1
    assert not (destination / "registry.global.json").exists()


@pytest.mark.skipif(os.name == "nt", reason="this qualification injects a POSIX SIGKILL")
@pytest.mark.parametrize("provider", ["sqlite", "file"])
@pytest.mark.parametrize("lease_change", [None, "renew", "release"])
def test_installed_core_recovers_confirmed_result_after_process_loss(
    core_python, tmp_path, monkeypatch, provider, lease_change,
):
    _exercise_confirmed_recovery(
        core_python, tmp_path, monkeypatch, provider, lease_change, resume_python=core_python,
    )


def _exercise_confirmed_recovery(
    core_python, tmp_path, monkeypatch, provider, lease_change, *, resume_python,
):
    workspace, runtime, registry, arguments = _prepare_task(
        tmp_path, monkeypatch, core_python, provider=provider, claim=False,
    )
    pause = workspace / "pause-validator"
    pause.touch()
    adapter = workspace / "original-adapter.py"
    adapter.write_text(HOST_SOURCE)
    arguments[arguments.index("--host-adapter-command-json") + 1] = json.dumps([core_python, "-I", str(adapter)])
    watched_validator = VALIDATOR_SOURCE.replace(
        "json.load(sys.stdin)\n",
        "json.load(sys.stdin)\n"
        "with pathlib.Path('validator-invocations').open('a') as log:\n"
        "    log.write('called\\n')\n",
        1,
    )
    arguments[arguments.index("--validation-command-json") + 1] = json.dumps(
        [core_python, "-I", "-c", watched_validator],
    )
    process = subprocess.Popen(_command(core_python, arguments), cwd=workspace,
        env=_environment(core_python), stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True)
    journal = None
    try:
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail(str(process.communicate()))
            for path in (runtime / "goals" / GOAL / "turns").glob("*.json"):
                if path.name.endswith(".lock.holder.json"):
                    continue
                candidate = json.loads(path.read_text())
                if "typed_result" in candidate.get("completed_phases", []) and (workspace / "validator-ready").exists():
                    journal = candidate
                    break
            if journal:
                break
            time.sleep(0.05)
        assert journal is not None, "the confirmed host result was not durably observed"
        process.send_signal(signal.SIGKILL)
        process.wait(timeout=10)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=10)
        pause.unlink(missing_ok=True)
        process.communicate(timeout=10)
    if lease_change is None:
        # A durable result awaiting validation still belongs to the original Turn.
        fresh = json.loads(_run(core_python, [*arguments, "--turn-instance-id", "replacement"],
                                workspace, expected=1).stdout)
        assert fresh["resume_turn_instance_id"] == journal["plan"]["transaction"]["turn_instance_id"]
        assert not any(fresh["effects"].values())
        assert (workspace / "host-invocations").read_text().splitlines() == ["called"]
    adapter.unlink()
    assert not journal.get("quota_spend")
    assert _spends(runtime) == 0
    validator_invocations = workspace / "validator-invocations"
    assert validator_invocations.read_text().splitlines() == ["called"]
    resume = _resume_without_adapter(arguments, journal["turn_key"], needs_validator=True)
    if lease_change:
        todo_id = journal["plan"]["work_contract"]["selected_todo"]["todo_id"]
        prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
        lease = json.loads(_run(core_python, [*prefix, "task-lease", "inspect", "--goal-id", GOAL,
            "--todo-id", todo_id], workspace).stdout)["lease"]
        _run(core_python, [*prefix, "task-lease", lease_change, "--goal-id", GOAL,
            "--todo-id", todo_id, "--owner", AGENT, "--idempotency-key", lease["idempotency_key"],
            "--expected-version", str(lease["version"])], workspace)
        rejected = json.loads(_run(core_python, resume, workspace, expected=1).stdout)
        assert rejected["status"] == "failed"
        assert validator_invocations.read_text().splitlines() == ["called"]
        assert rejected["validation"]["status"] == "unavailable"
        assert "original task lease" in rejected["validation"]["summary"].lower()
        assert rejected["effects"]["host_invoked"] is False
        assert rejected["effects"]["state_written"] is False
        assert rejected["effects"]["quota_spent"] is False
        assert _spends(runtime) == 0
        readback = json.loads(_run(core_python, [*prefix, "todo", "list", "--goal-id", GOAL,
            "--todo-id", todo_id], workspace).stdout)
        assert readback["todo"]["status"] == "open"
        assert (workspace / "host-invocations").read_text().splitlines() == ["called"]
        return
    journal_path = runtime / "goals" / GOAL / "turns" / f"{journal['turn_key'].removeprefix('sha256:')}.json"
    before = journal_path.read_bytes()
    replay = _resume_without_adapter(arguments, journal["turn_key"], needs_validator=False)
    # Supplying the original adapter cannot stand in for the missing validator.
    adapter_arg = arguments[arguments.index("--host-adapter-command-json") + 1]
    for command in (replay, [*replay, "--host-adapter-command-json", adapter_arg]):
        missing_validator = json.loads(_run(resume_python, command, workspace, expected=1).stdout)
        assert missing_validator["status"] == "unavailable"
        assert "--validation-command-json" in missing_validator["reason"]
        assert all(value is False for value in missing_validator["effects"].values())
        assert journal_path.read_bytes() == before
    result = json.loads(_run(resume_python, resume, workspace).stdout)
    assert _assert_committed(resume_python, workspace, runtime, result) == journal["turn_key"]
    assert result["effects"]["host_invoked"] is False
    # Replay from the original installation after recovery has committed.
    settled = json.loads(_run(core_python, replay, workspace).stdout)
    assert settled["replayed"] is True and all(value is False for value in settled["effects"].values())
    assert json.loads(journal_path.read_text())["quota_spend"]["slots"] == 1
    assert _spends(runtime) == 1
    assert (workspace / "host-invocations").read_text().splitlines() == ["called"]
    assert validator_invocations.read_text().splitlines() == ["called", "called"]


def test_installed_core_resume_without_adapter_refuses_new_host_attempt(core_python, task):
    workspace, runtime, _, arguments = task
    host_script = workspace / "invalid-adapter.py"
    host_script.write_text(HOST_SOURCE.replace("'result_kind':'validated_completion'", "'result_kind':'invalid'"))
    arguments[arguments.index("--host-adapter-command-json") + 1] = json.dumps([core_python, "-I", str(host_script)])
    launch = json.loads(_run(core_python, arguments, workspace, expected=1).stdout)
    assert launch["validation_stage"] == "host_result_contract" and launch["effects"]["host_invoked"] is True
    key = launch["resume_turn_key"]
    journal = runtime / "goals" / GOAL / "turns" / f"{key.removeprefix('sha256:')}.json"
    before = journal.read_bytes()
    recovery = _resume_without_adapter(arguments, key, needs_validator=True)
    refused = json.loads(_run(core_python, [*recovery, "--retry-failed-turn"], workspace, expected=1).stdout)
    assert refused["status"] == "unavailable"
    assert "--host-adapter-command-json" in refused["reason"]
    assert all(value is False for value in refused["effects"].values())
    assert journal.read_bytes() == before
    assert _spends(runtime) == 0
    assert (workspace / "host-invocations").read_text().splitlines() == ["called"]


def test_installed_core_rejects_unverified_artifact_without_settlement(core_python, task):
    workspace, runtime, _, arguments = task
    invalid = list(arguments)
    host = invalid.index("--host-adapter-command-json") + 1
    invalid[host] = json.dumps([core_python, "-I", "-c", HOST_SOURCE.replace(
        "[n*n for n in range(8)]", "[0,1,4,9,16,25,36,50]",
    )])
    result = json.loads(_run(core_python, invalid, workspace, expected=1).stdout)
    assert result["status"] == "failed"
    assert result["effects"]["host_invoked"] is True
    assert result["effects"]["state_written"] is False
    assert result["effects"]["quota_spent"] is False
    assert _spends(runtime) == 0
    assert (workspace / "host-invocations").read_text().splitlines() == ["called"]


def test_installed_core_codex_prepares_only_an_admitted_valid_request(core_python, task, tmp_path, monkeypatch):
    from tests.control_plane.host_process_fixture import assert_host_task_context
    from tests.test_loopx_turn_codex_cli import _fake_codex

    workspace, runtime, registry, _ = task
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    todo = json.loads(_run(core_python, [*prefix, "todo", "list", "--goal-id", GOAL], workspace).stdout)
    todo_id = todo["todos"][0]["todo_id"]
    lease = json.loads(_run(core_python, [*prefix, "task-lease", "inspect", "--goal-id", GOAL,
        "--todo-id", todo_id], workspace).stdout)["lease"]
    _run(core_python, [*prefix, "task-lease", "release", "--goal-id", GOAL, "--todo-id", todo_id,
        "--owner", AGENT, "--idempotency-key", lease["idempotency_key"],
        "--expected-version", str(lease["version"])], workspace)
    binary, log = _fake_codex(tmp_path)
    # The native Codex CLI receives the project directory as `-C <project>`
    # (thread/start `cwd` on the app-server transport), not through any
    # particular spawned process working directory. Honor that request here
    # so the prompt lands in the project the host actually bound; a host
    # that stops sending the project directory fails this test instead of
    # writing to a stray cwd. Anchored on the prompt-capture block, which
    # #10962 left unchanged (the former `turn_key = re.search(...)` anchor
    # no longer matches the fake script and silently inserted nothing).
    binary.write_text(binary.read_text().replace(
        'if os.environ.get("FAKE_CODEX_PROMPT_CAPTURE"):\n'
        '    pathlib.Path(os.environ["FAKE_CODEX_PROMPT_CAPTURE"]).write_text(prompt, encoding="utf-8")',
        'if os.environ.get("FAKE_CODEX_PROMPT_CAPTURE"):\n'
        '    pathlib.Path(os.environ["FAKE_CODEX_PROMPT_CAPTURE"]).write_text(prompt, encoding="utf-8")\n'
        'pathlib.Path(cwd_val or ".").joinpath("worker-prompt.txt")'
        '.write_text(prompt, encoding="utf-8")',
    ).replace(
        'result.update(json.loads(os.environ.get("FAKE_CODEX_RESULT_FIELDS", "{}")))',
        'pathlib.Path("squares.json").write_text(json.dumps([n*n for n in range(8)]))\n'
        'result.update(json.loads(os.environ.get("FAKE_CODEX_RESULT_FIELDS", "{}")))',
    ))
    home = tmp_path / "codex-home"
    home.mkdir()
    prompt_path = tmp_path / "worker-prompt.txt"
    environment = {
        "FAKE_CODEX_LOG": str(log), "CODEX_HOME": str(home),
        "FAKE_CODEX_PROMPT_CAPTURE": str(prompt_path),
    }
    command = [*prefix, "turn", "run-once", "--host", "codex-cli", "--goal-id", GOAL,
        "--agent-id", AGENT, "--todo-id", todo_id, "--project", str(workspace),
        "--codex-bin", str(binary), "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
        "--codex-sandbox", "read-only", "--no-global-sync", "--execute"]
    refused = json.loads(_run(core_python, [*command, "--turn-instance-id", "invalid-request",
        "--validation-command-json", "{"], workspace, environment=environment, expected=1).stdout)
    assert all(value is False for value in refused["effects"].values())
    held = json.loads(_run(core_python, [*prefix, "task-lease", "inspect", "--goal-id", GOAL,
        "--todo-id", todo_id], workspace).stdout)
    assert held["active"] is False and not log.exists() and _spends(runtime) == 0
    result = json.loads(_run(core_python, [*command, "--turn-instance-id", "admitted-request",
        "--validation-command-json", json.dumps([core_python, "-I", "-c", VALIDATOR_SOURCE])],
        workspace, environment=environment).stdout)
    assert result["status"] == "committed" and result["validation"]["status"] == "passed", result
    assert json.loads((workspace / "squares.json").read_text()) == [0, 1, 4, 9, 16, 25, 36, 49]
    prompt = (workspace / "worker-prompt.txt").read_text(encoding="utf-8")
    instructions, task_context_json = prompt.split("Turn request:\n", 1)
    assert "one_step means one work segment, not one operation" in instructions
    assert "largest coherent work segment you can reliably complete and verify with your capabilities" in instructions
    assert "same verifiable outcome in one Todo" in instructions
    assert "dependency, approval or validation boundaries" in instructions
    assert "isolate the smallest blocked Todo" in instructions
    assert "exact blocking action and verification check" in instructions
    assert "continue runnable independent work" in instructions
    model_input = json.loads(task_context_json)
    capture = Path(model_input["detail_ref"]["captured_decision"]["path"])
    original = json.loads(capture.read_text(encoding="utf-8"))
    for field in ("agent_todo_command_template", "user_action_command_template", "user_gate_command_template"):
        command_template = original["todo_write_hint"][field]
        assert command_template.startswith("loopx todo add")
        assert command_template not in prompt
    assert original["promotion_readiness_warning"]["requires_readiness_run"] is True
    spend_policy = original["heartbeat_recommendation"]["spend_policy"]
    assert "append exactly one heartbeat spend" in spend_policy
    assert "one_step: mode, not an operation limit" in spend_policy
    assert "append exactly one heartbeat spend" not in prompt
    captured_bytes = capture.read_bytes()
    assert original["execution_preparation"]["lease_proof"]["expected_version"] > 0
    assert original["interaction_contract"]["cli_channel"]["execution_preparation"] == original["execution_preparation"]
    model_task = model_input["task_context"]
    assert "promotion_readiness_warning" not in model_task
    assert "execution_preparation" not in model_task
    assert "execution_preparation" not in model_task["interaction_contract"]["agent_channel"]
    context = assert_host_task_context(model_input, original)
    assert "todo_write_hint" not in context
    assert "spend_policy" not in context["heartbeat_recommendation"]
    assert context["execution_profile"] == original["execution_profile"]
    users = context["interaction_contract"]["agent_channel"]["work_context"]["user_todos"]
    model_proof = users["authority_read"]["todo_read_model"]
    assert model_proof["schema_version"] == "loopx_todo_domain_read_record_v0"
    assert model_proof["records_sha256"] and "contract_fields" not in model_proof
    original_reader = json.loads(_run(core_python, [*prefix, "todo", "list", "--goal-id", GOAL, "--role", "user",
        "--status", "open", "--agent-id", AGENT], workspace).stdout)
    assert original_reader["authority_read"]["todo_read_model"]["contract_fields"]
    assert len(log.read_text().splitlines()) == 1 and _spends(runtime) == 1
    resume_command = [item for index, item in enumerate(command)
                      if item != "--todo-id" and (index == 0 or command[index - 1] != "--todo-id")]
    replay = json.loads(_run(core_python, [*resume_command, "--resume-turn-key", result["resume_turn_key"],
        "--validation-command-json", json.dumps([core_python, "-I", "-c", VALIDATOR_SOURCE])],
        workspace, environment=environment).stdout)
    model_input = json.loads(prompt_path.read_text(encoding="utf-8").split("Turn request:\n", 1)[1])
    capture = Path(model_input["detail_ref"]["captured_decision"]["path"])
    original = json.loads(capture.read_text(encoding="utf-8"))
    context = model_input["task_context"]
    assert original["agent_todo_summary"]["monitor_due_items"] == []
    assert original["user_todo_summary"]["gate_open_items"] == []
    assert "monitor_due_items" not in context["agent_todo_summary"]
    assert "gate_open_items" not in context["user_todo_summary"]
    detail = model_input["detail_ref"]
    user_summary = context["user_todo_summary"]
    expected_counts = original["user_todo_summary"]["work_counts"]
    if detail.get("offloaded_pointers"):
        assert context["agent_todo_summary"]["offloaded"] is True
        assert context["agent_todo_summary"]["open_count"] == original["agent_todo_summary"]["open_count"]
        assert "/agent_todo_summary" in detail["offloaded_pointers"]
        assert user_summary["offloaded"] is True
        assert user_summary["open_count"] == original["user_todo_summary"]["open_count"]
        assert user_summary["pointer"] == "/user_todo_summary"
        assert user_summary["pointer"] in detail["offloaded_pointers"]
        assert "work_counts" not in user_summary

        pointer = f"{user_summary['pointer']}/work_counts"
        reader = shlex.split(detail["context_read_command"])
        assert Path(reader[0]).resolve() == Path(core_python).resolve()
        assert reader[-2:] == ["--select", "<pointer>"]
        selected = subprocess.run(
            [*reader[:-1], pointer], cwd=workspace, env=_environment(core_python, environment),
            capture_output=True, text=True, check=True, timeout=45,
        )
        page = json.loads(selected.stdout)
        assert page["ok"] is True and page["offset"] == 0 and page["eof"] is True
        assert page["sha256"] == detail["captured_decision"]["sha256"]
        assert len(page["content"].encode("utf-8")) == page["total_bytes"]
        assert json.loads(page["content"])["selections"] == [{"pointer": pointer, "value": expected_counts}]
    else:
        assert (
            context["agent_todo_summary"]["first_executable_items"]
            == original["agent_todo_summary"]["first_executable_items"]
        )
        assert user_summary["work_counts"] == expected_counts
    assert model_input["source_decision_hash"] == original["contract_binding"]["content_hash"]
    assert replay["replayed"] is True and all(value is False for value in replay["effects"].values())
    assert len(log.read_text().splitlines()) == 1 and _spends(runtime) == 1
    assert capture.read_bytes() == captured_bytes


def test_installed_core_starts_one_checked_task_from_goal_text(core_python, tmp_path, monkeypatch):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project = tmp_path / "first-work"
    project.mkdir()
    objective = "生成并独立检查从零到七的平方值。"
    adapter = HOST_SOURCE.replace("request=json.load(sys.stdin)\n",
        f"request=json.load(sys.stdin)\nassert {objective!r} in json.dumps(request,ensure_ascii=False)\n")
    arguments = ["--format", "json", "start-goal", "--project", str(project),
        "--goal-text", objective, "--execute", "--host-adapter-command-json",
        json.dumps([core_python, "-I", "-c", adapter]), "--validation-command-json",
        json.dumps([core_python, "-I", "-c", VALIDATOR_SOURCE])]
    empty_path = tmp_path / "no-node"
    empty_path.mkdir()
    environment = {"PATH": str(empty_path)}
    refused = json.loads(_run(core_python, arguments, tmp_path, environment=environment, expected=1).stdout)
    assert refused["ok"] is False and refused["diagnostic_code"] == "node_unavailable"
    assert refused["runtime_requirement"]["runtime"] == "node"
    assert "Node.js" in refused["recommended_action"] and "original command" in refused["recommended_action"]
    markdown = _run(core_python, ["--format", "markdown", *arguments[2:]],
                    tmp_path, environment=environment, expected=1).stdout
    assert "Install or activate Node.js" in markdown and "repeat the original command" in markdown
    assert not list(project.iterdir())

    first = json.loads(_run(core_python, arguments, tmp_path).stdout)
    assert first["status"] == "committed" and first["validation"]["status"] == "passed"
    assert first["goal_id"] == "first-work-goal" and first["agent_id"] == "local-worker"
    assert first["effects"]["host_invoked"] and first["effects"]["quota_spent"]
    runtime = project / ".loopx/runtime"
    registry = project / ".loopx/registry.json"
    readback = json.loads(_run(core_python, ["--registry", str(registry), "--format", "json",
        "todo", "list", "--goal-id", first["goal_id"], "--todo-id", first["todo_id"]], project).stdout)
    assert readback["todo"]["status"] == "done"
    assert json.loads((project / "squares.json").read_text()) == [0, 1, 4, 9, 16, 25, 36, 49]
    repeated = json.loads(_run(core_python, arguments, tmp_path).stdout)
    assert repeated["replayed"] and repeated["resume_turn_key"] == first["resume_turn_key"]
    assert repeated["todo_id"] == first["todo_id"]
    assert all(value is False for value in repeated["effects"].values())
    rendered = _run(core_python, ["--format", "markdown", *arguments[2:]], tmp_path).stdout
    assert "Task completed and checked." in rendered and "artifact:squares.json" in rendered
    assert "quota_spent" not in rendered and "turn_instance_id" not in rendered
    changed = list(arguments)
    changed[changed.index("--goal-text") + 1] = "Start an unrelated task."
    registry_before = registry.read_bytes()
    denied = json.loads(_run(core_python, changed, tmp_path, expected=1).stdout)
    assert "already connected" in denied["error"]
    assert registry.read_bytes() == registry_before
    assert (project / "host-invocations").read_text().splitlines() == ["called"]
    spends = runtime / "goals" / first["goal_id"] / "runs/index.jsonl"
    assert spends.read_text().count("quota_slot_spent") == 1


def _warm_effect_runtime_without_caller_node(core_python, cwd, path):
    command = [core_python, "-I", "-c",
        "from loopx.control_plane.effect_runtime import effect_runtime_result; "
        "assert effect_runtime_result('runtime.ping', {})['ready'] is True"]
    for overrides in (None, {"PATH": path}):
        ping = subprocess.run(command, cwd=cwd, env=_environment(core_python, overrides),
            capture_output=True, text=True, timeout=60)
        assert ping.returncode == 0, (ping.stdout, ping.stderr)


@pytest.mark.parametrize("host", ["generic-cli", "codex-cli"])
@pytest.mark.parametrize("warm", [False, True], ids=["cold-runtime", "warm-runtime"])
def test_installed_core_first_task_preflights_caller_node(core_python, tmp_path, monkeypatch, host, warm):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.control_plane.host_process_fixture import write_python_host_fixture
    from tests.test_loopx_turn_codex_cli import _fake_codex

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "tcp")
    project = tmp_path / "project"
    binaries = tmp_path / "bin"
    outdated = tmp_path / "outdated-node"
    for directory in (project, binaries, outdated):
        directory.mkdir()
    write_python_host_fixture(outdated / "node", "#!/usr/bin/env python3\nprint('v22.22.2')\n")
    fixture_path = os.pathsep.join([str(binaries), str(Path(core_python).parent)])
    environment = {}
    arguments = ["--format", "json", "start-goal", "--project", str(project), "--host", host,
        "--goal-text", "Independently check the requested result.", "--execute"]
    if host == "generic-cli":
        arguments += ["--host-adapter-command-json", json.dumps([core_python, "-I", "-c", HOST_SOURCE])]
        check = VALIDATOR_SOURCE
        log = project / "host-invocations"
    else:
        fake, log = _fake_codex(tmp_path)
        script = fake if os.name != "nt" else fake.with_suffix(".py")
        write_python_host_fixture(binaries / "codex", script.read_text(encoding="utf-8"))
        environment = {
            "CODEX_HOME": str(tmp_path / "codex-home"),
            "FAKE_CODEX_LOG": str(log),
            "FAKE_CODEX_RESULT_FIELDS": json.dumps({
                "result_kind": "validated_completion", "summary": "Inventory total: 19",
                "work_evidence": ["artifact:fixture-inventory"], "validation_evidence": ["check:fixture-sum"],
            }),
        }
        check = "import json,sys; assert json.load(sys.stdin)['summary'] == f'Inventory total: {sum([2, 6, 11])}'"
    arguments += ["--validation-command-json", json.dumps([core_python, "-I", "-c", check])]

    if warm:
        _warm_effect_runtime_without_caller_node(core_python, tmp_path, fixture_path)

    for path in (fixture_path, os.pathsep.join([str(outdated), fixture_path])):
        refused = json.loads(_run(core_python, arguments, tmp_path,
            environment={**environment, "PATH": path}, expected=1).stdout)
        assert refused.get("diagnostic_code") == "node_unavailable", (
            refused.get("status"), refused.get("error_code"), refused.get("validation_stage")
        )
        assert "repeat the original command" in refused["recommended_action"]
        assert not list(project.iterdir()) and not log.exists()

    environment["PATH"] = fixture_path + os.pathsep + os.environ["PATH"]
    first = json.loads(_run(core_python, arguments, tmp_path, environment=environment).stdout)
    assert first["status"] == "committed" and first["validation"]["status"] == "passed"
    replay = json.loads(_run(core_python, arguments, tmp_path, environment=environment).stdout)
    assert replay["replayed"] and replay["resume_turn_key"] == first["resume_turn_key"]
    assert not any(replay["effects"].values()) and len(log.read_text().splitlines()) == 1
    spends = project / ".loopx/runtime/goals" / first["goal_id"] / "runs/index.jsonl"
    assert spends.read_text().count("quota_slot_spent") == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("write", [False, True], ids=["read-only", "write-report"])
def test_installed_core_starts_and_replays_a_checked_codex_goal(core_python, tmp_path, monkeypatch, provider, write):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.control_plane.host_process_fixture import write_python_host_fixture
    from tests.test_loopx_turn_codex_cli import _fake_codex

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime = tmp_path / "inventory", tmp_path / "runtime"
    project.mkdir()
    (project / "inventory.json").write_text("[2, 6, 11]", encoding="utf-8")
    _configure_first_goal_storage(core_python, project, runtime, provider)
    objective = "Read the inventory and independently check the total."
    check = """import json,pathlib,sys
record = json.load(sys.stdin)
expected = sum(json.loads(pathlib.Path('inventory.json').read_text()))
assert record['summary'] == f'Inventory total: {expected}'
assert record['result_kind'] == 'validated_completion'
"""
    if write:
        check += "assert pathlib.Path('reports/total.txt').read_text() == str(expected)\n"
    command = ["--runtime-root", str(runtime), "--format", "json", "start-goal", "--execute",
        "--host", "codex-cli", "--project", str(project), "--goal-text", objective,
        "--validation-command-json", json.dumps([core_python, "-I", "-c", check])]
    if write:
        command += ["--write-dir", "reports"]
    binaries = tmp_path / "bin"
    binaries.mkdir()
    home = tmp_path / "codex-home"
    home.mkdir()
    node = shutil.which("node")
    assert node is not None
    isolated_node = binaries / Path(node).name
    if os.name == "nt":
        shutil.copy2(node, isolated_node)
    else:
        isolated_node.symlink_to(node)
    fake, log = _fake_codex(tmp_path)
    environment = {
        "PATH": os.pathsep.join([str(binaries), str(Path(core_python).parent)]),
        "CODEX_HOME": str(home),
        "FAKE_CODEX_LOG": str(log),
    }
    assert shutil.which("codex", path=environment["PATH"]) is None
    missing = json.loads(_run(core_python, command, tmp_path, environment=environment, expected=1).stdout)
    assert "Codex CLI executable is unavailable" in missing["error"]
    assert not (project / ".loopx").exists() and not log.exists()

    source = fake if os.name != "nt" else fake.with_suffix(".py")
    behavior = [f"assert {objective!r} in prompt",
                "total = sum(json.loads(pathlib.Path('inventory.json').read_text()))"]
    if write:
        behavior.extend([
            "import tomllib",
            "settings = tomllib.loads('\\n'.join(args[i+1] for i,a in enumerate(args) if a == '-c'))",
            "profile = settings['permissions'][settings['default_permissions']]",
            "assert profile['extends'] == ':read-only' and settings['approval_policy'] == 'never'",
            "assert profile['filesystem'] == {str(pathlib.Path('reports').resolve()): 'write'}",
            "assert '--sandbox' not in args and '--strict-config' in args and '--ignore-rules' in args",
            "task = json.loads(prompt.split('Turn request:\\n', 1)[1])['task_context']",
            "assert task['goal_boundary']['write_scope'] == ['reports/**']",
            "pathlib.Path('reports').mkdir()",
            "pathlib.Path('reports/total.txt').write_text(str(total))",
        ])
    else:
        behavior.extend([
            "import tomllib",
            "settings = tomllib.loads('\\n'.join(args[i+1] for i,a in enumerate(args) if a == '-c'))",
            "assert settings['sandbox_mode'] == 'read-only' and settings['approval_policy'] == 'never'",
            "assert os.environ.get('OAR_CODEX_SANDBOX') == 'read-only'",
            "assert '--sandbox' not in args",
        ])
    behavior.append(
        "result.update(result_kind='validated_completion', summary=f'Inventory total: {total}', "
        "work_evidence=['artifact:inventory.json'], validation_evidence=['check:inventory-total'])"
    )
    executable = write_python_host_fixture(binaries / "codex", source.read_text(encoding="utf-8").replace(
        "result.update(json.loads(os.environ.get(\"FAKE_CODEX_RESULT_FIELDS\", \"{}\")))",
        "\n".join(behavior),
    ))
    if write:
        for scope in (".loopx/runtime", ".", "../outside", "two words"):
            denied = json.loads(_run(core_python, [*command[:-1], scope], tmp_path,
                environment=environment, expected=1).stdout)
            assert "--write-dir must" in denied["error"]
        scoped_runtime = list(command)
        scoped_runtime[1] = str(project / "reports/runtime")
        denied = json.loads(_run(core_python, scoped_runtime, tmp_path, environment=environment, expected=1).stdout)
        assert "separate from the goal and runtime state" in denied["error"]
        (project / "reports").mkdir()
        mutable = write_python_host_fixture(project / "reports/checker", "raise SystemExit(0)\n")
        scoped_checker = list(command)
        scoped_checker[scoped_checker.index("--validation-command-json") + 1] = json.dumps([str(mutable)])
        denied = json.loads(_run(core_python, scoped_checker, tmp_path, environment=environment, expected=1).stdout)
        assert "Keep the independent checker outside" in denied["error"]
        mutable.unlink()
        mutable.with_suffix(".py").unlink(missing_ok=True)
        (project / "reports").rmdir()
        assert not (project / ".loopx").exists() and not log.exists()
    # Stop after the native result is durable and before the independent check.
    interrupted = os.name == "posix"
    if interrupted:
        command_with_fault = _command(core_python, command)
        command_with_fault[3] = """import os, signal
from loopx.control_plane.turn_driver import command_validation
def interrupt_validator(*args, **kwargs):
    return lambda *_: os.kill(os.getpid(), signal.SIGKILL)
command_validation.build_loopx_turn_command_validator = interrupt_validator
""" + command_with_fault[3]
        stopped = subprocess.run(command_with_fault, cwd=tmp_path, env=_environment(core_python, environment),
            capture_output=True, text=True, timeout=90)
        assert stopped.returncode == -signal.SIGKILL, (stopped.stdout, stopped.stderr)
        (journal,) = [path for path in (runtime / "goals/inventory-goal/turns").glob("*.json")
                      if not path.name.endswith(".lock.holder.json")]
        recorded = json.loads(journal.read_text())
        assert recorded["host_result"]["summary"] == "Inventory total: 19"
        assert "typed_result" in recorded["completed_phases"]
        executable.unlink()

    first = json.loads(_run(core_python, command, tmp_path, environment=environment).stdout)
    assert first["status"] == "committed" and first["validation"]["status"] == "passed"
    assert first["result_kind"] == "validated_completion"
    assert first["effects"]["host_invoked"] is (not interrupted)
    assert first["effects"]["quota_spent"]
    registry = project / ".loopx/registry.json"
    registry_bytes = registry.read_bytes()
    receipt = json.loads(_run(core_python, ["--registry", str(registry), "--runtime-root", str(runtime),
        "--format", "json", "todo", "list", "--goal-id", first["goal_id"], "--todo-id", first["todo_id"]],
        project, environment=environment).stdout)
    assert receipt["todo"]["status"] == "done"
    executable.unlink(missing_ok=True)
    replay = json.loads(_run(core_python, command, tmp_path, environment=environment).stdout)
    assert replay["replayed"] and replay["resume_turn_key"] == first["resume_turn_key"]
    assert replay["todo_id"] == first["todo_id"] and not any(replay["effects"].values())
    different = list(command)
    if write:
        different[-1] = "different-report"
    else:
        different[different.index("--host") + 1] = "generic-cli"
        different += ["--host-adapter-command-json", json.dumps([core_python])]
    denied = json.loads(_run(core_python, different, tmp_path, environment=environment, expected=1).stdout)
    assert "already connected" in denied["error"] and registry.read_bytes() == registry_bytes
    assert len(log.read_text().splitlines()) == 1
    assert (runtime / "goals" / first["goal_id"] / "runs/index.jsonl").read_text().count("quota_slot_spent") == 1


def test_installed_core_rejects_incompatible_codex_before_write_registration(core_python, tmp_path):
    from tests.control_plane.host_process_fixture import write_python_host_fixture

    project = tmp_path / "inventory"
    project.mkdir()
    write_python_host_fixture(tmp_path / "codex", """#!/usr/bin/env python3
import pathlib, sys
if sys.argv[1:] == ["app-server", "--strict-config", "--ignore-rules", "--help"]:
    pathlib.Path("probed").touch()
    print("private host diagnostic", file=sys.stderr)
    raise SystemExit(2)
raise SystemExit(0)
""")
    runtime = tmp_path / "runtime"
    arguments = ["--runtime-root", str(runtime), "--format", "json", "start-goal", "--execute",
        "--host", "codex-cli", "--project", str(project), "--write-dir", "reports",
        "--goal-text", "Write a report.", "--validation-command-json", json.dumps([core_python])]
    environment = {"PATH": os.pathsep.join([str(tmp_path), os.environ["PATH"]])}
    result = _run(core_python, arguments, tmp_path, environment=environment, expected=1)
    assert (project / "probed").is_file()
    assert "--ignore-rules" in json.loads(result.stdout)["error"]
    assert "private host diagnostic" not in result.stdout + result.stderr
    assert not (project / ".loopx").exists() and not (runtime / "goals").exists()


@pytest.mark.parametrize("invalid", ["missing-validator", "invalid-adapter", "owned-goal"])
def test_installed_core_start_goal_preflights_before_creation(core_python, tmp_path, invalid):
    arguments = ["--format", "json", "start-goal", "--project", str(tmp_path),
        "--goal-text", "Produce a checked report.", "--execute"]
    environment = None
    if invalid == "owned-goal":
        arguments += ["--goal-id", "native-owned-goal", "--host-adapter-command-json", json.dumps([core_python]),
                      "--validation-command-json", json.dumps([core_python])]
        environment = {"LOOPX_KUNLUNCODE_OUTER_CONTROLLER": "1", "LOOPX_KUNLUNCODE_OUTER_GOAL_ID": "native-owned-goal"}
    elif invalid == "missing-validator":
        arguments += ["--host-adapter-command-json", json.dumps([core_python])]
    else:
        arguments += ["--host-adapter-command-json", "[]",
                      "--validation-command-json", json.dumps([core_python])]
    refused = json.loads(_run(core_python, arguments, tmp_path, expected=1, environment=environment).stdout)
    assert refused["ok"] is False
    if invalid == "owned-goal":
        assert refused["error_code"] == "kunluncode_outer_controller_write_owned"
    assert not (tmp_path / ".loopx").exists()


@pytest.mark.parametrize("unavailable_option", ["--host-adapter-command-json", "--validation-command-json"])
def test_installed_core_first_task_can_retry_after_correcting_an_unavailable_program(
    core_python, tmp_path, monkeypatch, unavailable_option,
):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    arguments = ["--format", "json", "start-goal", "--project", str(tmp_path),
        "--goal-text", "Produce and independently check the squares from zero to seven.", "--execute",
        "--host-adapter-command-json", json.dumps([core_python, "-I", "-c", HOST_SOURCE]),
        "--validation-command-json", json.dumps([core_python, "-I", "-c", VALIDATOR_SOURCE])]
    unavailable = list(arguments)
    unavailable[unavailable.index(unavailable_option) + 1] = json.dumps([str(tmp_path / "missing.exe")])

    refused = json.loads(_run(core_python, unavailable, tmp_path, expected=1).stdout)
    assert not (tmp_path / ".loopx").exists()
    assert not (tmp_path / "host-invocations").exists()
    assert unavailable_option in refused["error"] and "unavailable" in refused["error"]

    result = json.loads(_run(core_python, arguments, tmp_path).stdout)
    assert result["status"] == "committed" and result["validation"]["status"] == "passed"
    assert json.loads((tmp_path / "squares.json").read_text()) == [0, 1, 4, 9, 16, 25, 36, 49]
    assert (tmp_path / "host-invocations").read_text().splitlines() == ["called"]


@pytest.mark.skipif(os.name != "posix", reason="uses POSIX project-relative executable resolution")
def test_installed_core_first_task_uses_project_tools_and_replays_after_they_are_removed(
    core_python, tmp_path, monkeypatch,
):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project = tmp_path / "project"
    scripts = project / "tools"
    scripts.mkdir(parents=True)
    runner, check = scripts / "fixture-task-runner", scripts / "fixture-task-check"
    for path, source in ((runner, HOST_SOURCE), (check, VALIDATOR_SOURCE)):
        path.write_text("#!/usr/bin/env python3\n" + source)
        path.chmod(0o700)
    environment = {"PATH": "tools" + os.pathsep + os.environ["PATH"]}
    arguments = ["--format", "json", "start-goal", "--project", str(project),
        "--goal-text", "Produce and independently check the squares from zero to seven.", "--execute",
        "--host-adapter-command-json", json.dumps(["./tools/fixture-task-runner"]),
        "--validation-command-json", json.dumps(["fixture-task-check"])]

    first = json.loads(_run(core_python, arguments, tmp_path, environment=environment).stdout)
    assert first["status"] == "committed" and first["validation"]["status"] == "passed"
    runner.unlink()
    check.unlink()
    replay = json.loads(_run(core_python, arguments, tmp_path, environment=environment).stdout)
    assert replay["replayed"] and replay["resume_turn_key"] == first["resume_turn_key"]
    assert not any(replay["effects"].values())
    assert (project / "host-invocations").read_text().splitlines() == ["called"]


@pytest.mark.skipif(os.name != "posix", reason="uses a stand-alone Codex CLI fixture")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_installed_core_starts_and_replays_a_checked_role_goal(core_python, tmp_path, monkeypatch, provider):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from tests.control_plane.host_process_fixture import write_python_host_fixture
    from tests.control_plane.test_codex_role_preview import _codex_fixture

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    role_directory = project / "reports"
    role_directory.mkdir(parents=True)
    _configure_first_goal_storage(core_python, project, runtime, provider)
    binary = _codex_fixture(tmp_path, marker="total.txt", expected="19", collide=False, reset_usage=False)
    (tmp_path / "codex").symlink_to(binary)
    environment = {"PATH": os.pathsep.join([str(tmp_path), os.environ["PATH"]]),
                   "CODEX_HOME": str(tmp_path / "codex-home")}
    check = "import json,pathlib,sys; json.load(sys.stdin); assert pathlib.Path('reports/total.txt').read_text() == '19'"
    command = ["--runtime-root", str(runtime), "--format", "json", "start-goal", "--execute",
               "--host", "codex-cli", "--project", str(project), "--goal-text", "Write the checked inventory total.",
               "--validation-command-json", json.dumps([core_python, "-I", "-c", check]),
               "--codex-controller-worker-preview", "reports", "--timeout-seconds", "25"]
    invalid = [*command[:-1], "0"]
    denied = json.loads(_run(core_python, invalid, tmp_path, environment=environment, expected=1).stdout)
    assert "positive --timeout-seconds" in denied["error"]
    mutable = write_python_host_fixture(role_directory / "checker", "raise SystemExit(0)\n")
    invalid = command.copy()
    invalid[invalid.index("--validation-command-json") + 1] = json.dumps([str(mutable)])
    denied = json.loads(_run(core_python, invalid, tmp_path, environment=environment, expected=1).stdout)
    assert "outside the role workspace" in denied["error"]
    assert not (project / ".loopx").exists()
    activity = tmp_path / "native-actions.jsonl"
    assert not activity.exists()

    first = json.loads(_run(core_python, command, tmp_path, environment=environment).stdout)
    assert first["status"] == "committed" and first["validation"]["status"] == "passed"
    assert (role_directory / "total.txt").read_text() == "19"
    assert [json.loads(row) for row in activity.read_text().splitlines()] == [
        ["controller-session", False], ["worker-session", False], ["controller-session", True],
    ]
    registry = project / ".loopx/registry.json"
    goal = next(row for row in json.loads(registry.read_text())["goals"] if row["id"] == first["goal_id"])
    assert goal["coordination"]["write_scope"] == ["reports/**"]
    scope = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    todo = json.loads(_run(core_python, [*scope, "todo", "list", "--goal-id", first["goal_id"],
        "--todo-id", first["todo_id"]], project, environment=environment).stdout)["todo"]
    assert todo["required_write_scopes"] == ["reports/**"]
    journal = json.loads(_run(core_python, [*scope, "turn", "inspect-journal", "--goal-id", first["goal_id"],
        "--agent-id", first["agent_id"], "--turn-key", first["resume_turn_key"]],
        project, environment=environment).stdout)
    assert journal["codex_role_configuration"] == {"host": "codex-cli", "execution_mode": "isolated-headless",
        "iteration_context": "fresh", "operator_input": False}
    address = [*scope, "turn", "inspect-journal", "--goal-id", first["goal_id"], "--agent-id", first["agent_id"],
               "--turn-instance-id", first["turn_instance_id"]]
    found = json.loads(_run(core_python, [*address, "--match-codex-controller-session", "controller-session"],
        project, environment=environment).stdout)
    assert found.pop("turn_address") == {"goal_id": first["goal_id"], "agent_id": first["agent_id"],
        "turn_instance_id": first["turn_instance_id"], "turn_key": first["resume_turn_key"]}
    assert found == journal
    for requested, reason in (
        ([*address[:-1], "unrecorded-request"], "No confirmed journal"),
        ([*address, "--match-codex-controller-session", "worker-session"], "original native Controller session"),
    ):
        refused = json.loads(_run(core_python, requested, project, environment=environment, expected=1).stdout)
        assert refused["ok"] is False and reason in refused["error"] and refused["effects"] == []
    retry = json.loads(_run(core_python, command, tmp_path, environment=environment).stdout)
    assert retry["replayed"] and retry["resume_turn_key"] == first["resume_turn_key"]
    assert not any(retry["effects"].values())
    changed = json.loads(_run(core_python, [*command[:-1], "30"], tmp_path,
        environment=environment, expected=1).stdout)
    assert "original start request" in changed["error"]
    assert len(activity.read_text().splitlines()) == 3
    spends = runtime / "goals" / first["goal_id"] / "runs/index.jsonl"
    assert spends.read_text().count("quota_slot_spent") == 1


def _configure_first_goal_storage(core_python, project, runtime, provider):
    setup = '''import sys
from pathlib import Path
from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
from loopx.capabilities.machine_configuration.contract import MACHINE_CONFIGURATION_SCHEMA
from loopx.capabilities.machine_configuration.store import configure_machine_configuration
configuration={'schema_version':MACHINE_CONFIGURATION_SCHEMA,'namespaces':{'goal_storage':{
'schema_version':'loopx_goal_storage_defaults_v1','new_goal_provider':sys.argv[2],
'canonical_creation':True,'new_goal_handoff_mode':'hard_lease'}}}
arguments={'runtime_root':Path(sys.argv[1]),'configuration':configuration,
'registry':build_builtin_machine_configuration_registry()}
preview=configure_machine_configuration(**arguments)
result=configure_machine_configuration(**arguments,execute=True,expected_plan_revision=preview['plan_revision'])
assert result['readback_verified']
'''
    configured = subprocess.run([core_python, "-I", "-c", setup, str(runtime), provider], cwd=project,
        env=_environment(core_python), capture_output=True, text=True, timeout=45)
    assert configured.returncode == 0, configured.stderr


@pytest.mark.skipif(os.name != "posix", reason="uses a stand-alone executable checker")
@pytest.mark.parametrize("provider", ["sqlite", "file"])
def test_installed_core_retries_saved_first_turn(core_python, tmp_path, monkeypatch, provider):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project = tmp_path / "first-work"
    project.mkdir()
    runtime = project / ".loopx/runtime"
    registry = project / ".loopx/registry.json"
    check = tmp_path / "independent-check"
    index = runtime / "goals/first-work-goal/runs/index.jsonl"
    checker_source = VALIDATOR_SOURCE.replace("json.load(sys.stdin)",
        "json.load(sys.stdin)\nwith pathlib.Path('checker-invocations').open('a') as f:f.write('checked\\n')")
    check.write_text(f"#!{core_python}\n{checker_source}")
    check.chmod(0o700)
    parts = HOST_SOURCE.split("json.dump({", 1)
    adapter = f"{parts[0]}pathlib.Path({str(check)!r}).unlink()\njson.dump({{{parts[1]}"
    arguments = ["--format", "json", "start-goal", "--project", str(project),
        "--goal-text", "Produce and independently check the first report.", "--execute",
        "--host-adapter-command-json", json.dumps([core_python, "-I", "-c", adapter]),
        "--validation-command-json", json.dumps([str(check)])]
    retry = [*arguments, "--retry-failed-turn"]

    def run(argv, expected=0):
        return json.loads(_run(core_python, argv, project, expected=expected).stdout)

    refused = run(retry, expected=1)
    assert "No matching first Turn" in refused["error"]
    assert not list(project.iterdir())
    if provider == "file":
        _configure_first_goal_storage(core_python, project, runtime, provider)
    first = run(arguments, expected=1)
    key, todo_id = first["resume_turn_key"], first["todo_id"]
    assert first["validation"]["status"] == "inconclusive"
    assert first["effects"]["host_invoked"] and not first["effects"]["quota_spent"]
    assert "--retry-failed-turn" in first["recommended_action"]
    assert not (project / "checker-invocations").exists()
    assert not index.exists() or "quota_slot_spent" not in index.read_text()
    original_checker = f"#!{core_python}\n{checker_source}"
    check.write_text(original_checker)
    check.chmod(0o700)
    markdown = _run(core_python, ["--format", "markdown", *arguments[2:]], project, expected=1).stdout
    assert key in markdown and "with --retry-failed-turn" in markdown
    plain = run(arguments, expected=1)
    assert plain["replayed"] and not any(plain["effects"].values())
    assert not (project / "checker-invocations").exists()

    changed = list(retry)
    changed[changed.index("--validation-command-json") + 1] = json.dumps([str(check), "different-command"])
    refused = run(changed, expected=1)
    assert "No matching first Turn" in refused["error"]
    assert not (project / "checker-invocations").exists()
    before_registry = registry.read_bytes()
    recovered = run(retry)
    assert recovered["status"] == "committed" and recovered["validation"]["status"] == "passed"
    assert recovered["resume_turn_key"] == key and recovered["todo_id"] == todo_id
    assert recovered["turn_instance_id"] == first["turn_instance_id"]
    assert recovered["effects"]["quota_spent"] and not recovered["effects"]["host_invoked"]
    readback = run(["--registry", str(registry), "--format", "json",
        "todo", "list", "--goal-id", first["goal_id"], "--todo-id", todo_id])
    assert readback["todo"]["status"] == "done"
    assert readback["authority_read"]["source_authority"] == f"{provider}_v0"
    replay = run(retry)
    assert replay["replayed"] and not any(replay["effects"].values())
    assert replay["todo_id"] == todo_id and replay["resume_turn_key"] == key
    assert registry.read_bytes() == before_registry
    assert (project / "host-invocations").read_text().splitlines() == ["called"]
    assert (project / "checker-invocations").read_text().splitlines() == ["checked"]
    assert index.read_text().count("quota_slot_spent") == 1


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX SIGKILL")
@pytest.mark.parametrize("provider", ["sqlite", "file"])
@pytest.mark.parametrize("phase", ["registration", "initial-source"])
def test_installed_core_recovers_first_goal_publication(core_python, tmp_path, monkeypatch, provider, phase):
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "tcp")
    project = tmp_path / "first-work"
    project.mkdir()
    runtime = project / ".loopx/runtime"
    registry = project / ".loopx/registry.json"
    state = project / ".loopx/goals/first-work-goal/ACTIVE_GOAL_STATE.md"
    if provider == "file":
        _configure_first_goal_storage(core_python, project, runtime, provider)
    arguments = ["--format", "json", "start-goal", "--project", str(project),
        "--goal-text", "Produce and independently check the first report.", "--execute",
        "--host-adapter-command-json", json.dumps([core_python, "-I", "-c", HOST_SOURCE]),
        "--validation-command-json", json.dumps([core_python, "-I", "-c", VALIDATOR_SOURCE])]
    hook = """import os,signal
def kill_after(effect):
    def run(*args, **kwargs):
        effect(*args, **kwargs)
        os.kill(os.getpid(), signal.SIGKILL)
    return run
"""
    if phase == "registration":
        hook += """from loopx.control_plane.projects.registry_codec import ProjectRegistryTransaction
ProjectRegistryTransaction.commit=kill_after(ProjectRegistryTransaction.commit)
"""
    else:
        hook += """from loopx import bootstrap
bootstrap.atomic_write_state_text=kill_after(bootstrap.atomic_write_state_text)
"""
    command = _command(core_python, arguments)
    command[3] = hook + command[3]
    interrupted = subprocess.run(command, cwd=project, env=_environment(core_python),
        capture_output=True, text=True, timeout=90)
    assert interrupted.returncode == -signal.SIGKILL, (interrupted.stdout, interrupted.stderr)
    before = registry.read_bytes()
    (goal,) = json.loads(before)["goals"]
    assert goal["id"] == "first-work-goal" and goal["coordination"]["storage_target"]["provider"] == provider
    assert state.exists() == (phase == "initial-source")
    assert not (project / "host-invocations").exists()

    no_node = str(Path(core_python).parent)
    assert shutil.which("node", path=no_node) is None
    _warm_effect_runtime_without_caller_node(core_python, tmp_path, no_node)
    before_state = state.read_bytes() if state.is_file() else None
    refused = json.loads(_run(core_python, arguments, project,
        environment={"PATH": no_node}, expected=1).stdout)
    assert refused.get("diagnostic_code") == "node_unavailable", (
        refused.get("status"), refused.get("error_code"), refused.get("validation_stage")
    )
    assert "repeat the original command" in refused["recommended_action"]
    assert registry.read_bytes() == before
    assert (state.read_bytes() if state.is_file() else None) == before_state
    assert not list((runtime / "goals/first-work-goal/turns").glob("*.json"))
    assert not (project / "host-invocations").exists()

    _configure_first_goal_storage(core_python, project, runtime, "file" if provider == "sqlite" else "sqlite")
    changed = list(arguments)
    changed[changed.index("--goal-text") + 1] = "Start an unrelated task."
    denied = json.loads(_run(core_python, changed, project, expected=1).stdout)
    assert "already connected" in denied["error"] and registry.read_bytes() == before
    assert state.exists() == (phase == "initial-source")
    assert not (project / "host-invocations").exists()

    recovered = json.loads(_run(core_python, arguments, project).stdout)
    assert recovered["status"] == "committed" and recovered["validation"]["status"] == "passed"
    assert recovered["effects"]["host_invoked"] and recovered["effects"]["quota_spent"]
    assert recovered["turn_instance_id"] == goal["creation_operation_id"]
    assert state.is_file() and registry.read_bytes() == before
    readback = json.loads(_run(core_python, ["--registry", str(registry), "--format", "json",
        "todo", "list", "--goal-id", goal["id"], "--todo-id", recovered["todo_id"]], project).stdout)
    assert readback["todo"]["status"] == "done"
    assert readback["authority_read"]["source_authority"] == f"{provider}_v0"
    assert json.loads((project / "squares.json").read_text()) == [0, 1, 4, 9, 16, 25, 36, 49]
    replay = json.loads(_run(core_python, arguments, project, environment={"PATH": no_node}).stdout)
    assert replay["todo_id"] == recovered["todo_id"] and replay["resume_turn_key"] == recovered["resume_turn_key"]
    assert replay["replayed"] and not any(replay["effects"].values())
    assert (project / "host-invocations").read_text().splitlines() == ["called"]
    assert (runtime / "goals/first-work-goal/runs/index.jsonl").read_text().count("quota_slot_spent") == 1


@pytest.mark.skipif(os.environ.get("LOOPX_LIVE_CODEX_RECOVERY") != "1" or os.name == "nt",
                    reason="requires explicit live Codex usage and POSIX sleep")
def test_installed_core_live_codex_recovery(core_python, tmp_path, monkeypatch):
    """Interrupt native execution before LoopX settlement, then resume in a new process."""
    # Keep pytest's isolated HOME and all LoopX routes. Only the opted-in host
    # commands receive the explicitly selected authenticated Codex profile.
    profile = Path(os.environ.get("LOOPX_LIVE_CODEX_HOME", ""))
    assert profile.is_absolute() and profile.is_dir(), "set LOOPX_LIVE_CODEX_HOME to an authenticated profile"
    codex = shutil.which("codex")
    assert codex, "install and authenticate Codex before opting in"
    workspace, runtime, _, args = _prepare_task(
        tmp_path, monkeypatch, core_python, provider="sqlite", claim=False,
        task_text="Work in the current workspace only. Run sleep 20 before writing, unless this is a recovery "
                  "attempt. Then write squares.json here containing only the JSON array of squares of integers "
                  "0 through 7. Verify it. Report validated_completion, with artifact:squares.json evidence. "
                  "Do not touch other files or commit. This is an interruption recovery qualification.",
    )
    args[args.index("generic-cli")] = "codex-cli"
    args[args.index("--host-adapter-request-schema"):args.index("--validation-command-json")] = [
        "--codex-bin", codex, "--codex-sandbox", "workspace-write",
    ]

    def invoke(*extra, seconds=150, expected=0):
        proc = subprocess.run(
            [core_python, "-I", str(Path(core_python).with_name("loopx")), *args,
             "--timeout-seconds", str(seconds), *extra],
            cwd=workspace, env=_environment(core_python, {"CODEX_HOME": str(profile)}),
            capture_output=True, text=True, timeout=seconds + 60,
        )
        payload = json.loads(proc.stdout)
        assert proc.returncode == expected, payload.get("reason")
        return payload

    failed = invoke(seconds=12, expected=1)
    assert failed["reason"] == "codex_cli_timeout" and failed["effects"]["host_invoked"]
    assert not (workspace / "squares.json").exists() and _spends(runtime) == 0
    key = failed["resume_turn_key"]
    goal = runtime / "goals" / GOAL
    journal = goal / "turns" / (key.removeprefix("sha256:") + ".json")
    before = json.loads(journal.read_text())
    session, = (goal / "turn-sessions").glob("?" * 64 + ".json")
    binding = json.loads(session.read_text())
    assert binding["session_id"] and binding["todo_id"] == failed["receipt"]["lineage"]["todo_id"]
    assert before["host_attempt_count"] == 1 and before["host_recovery"]["kind"] == "resume_session"
    digest = hashlib.sha256(binding["session_id"].encode()).hexdigest()
    assert before["host_recovery"]["native_session_sha256"] == digest

    resume = ["--resume-turn-key", key]
    result = invoke(*resume, "--retry-failed-turn")
    assert result["status"] == "committed" and result["resume_turn_key"] == key
    assert result["receipt"]["lineage"] == failed["receipt"]["lineage"]
    assert result["validation"]["status"] == "passed" and result["effects"]["quota_spent"]
    assert json.loads((workspace / "squares.json").read_text()) == [0, 1, 4, 9, 16, 25, 36, 49]
    assert _spends(runtime) == 1
    replay = invoke(*resume)
    assert replay["replayed"] and not any(replay["effects"].values())
    assert json.loads(session.read_text()) == binding
    assert json.loads(journal.read_text())["host_attempt_count"] == 2 and _spends(runtime) == 1
    readback = _run(core_python, [*args[:args.index("turn")], "todo", "list", "--goal-id", GOAL,
                                  "--todo-id", binding["todo_id"]], workspace)
    assert json.loads(readback.stdout)["todo"]["status"] == "done"


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX process signals")
@pytest.mark.parametrize("effect", [False, True])
def test_installed_core_refuses_unwitnessed_host_retry(core_python, tmp_path, monkeypatch, effect):
    """Losing both processes cannot prove that dispatch was harmless."""
    import fcntl

    workspace, runtime, _, args = _prepare_task(
        tmp_path, monkeypatch, core_python, provider="sqlite", claim=False,
    )
    adapter = workspace / "pending.py"
    adapter.write_text("""import fcntl, json, os, pathlib, signal, sys, time
request = json.load(sys.stdin)
with pathlib.Path("attempts").open("a") as log:
    print(request["turn_key"], file=log)
if sys.argv[1] == "True":
    pathlib.Path("squares.json").write_text("[0,1,4,9,16,25,36,49]")
with pathlib.Path("pending").open("w") as pending:
    fcntl.flock(pending, fcntl.LOCK_EX)
    pathlib.Path("ready").touch()
    deadline = time.monotonic() + 30
    while not pathlib.Path("lose-host").exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    os.kill(os.getpid(), signal.SIGKILL)
""")
    args[args.index("--host-adapter-command-json") + 1] = json.dumps(
        [core_python, "-I", str(adapter), str(effect)]
    )
    original = [*args, "--turn-instance-id", "original-loss"]
    process = subprocess.Popen(
        _command(core_python, original), cwd=workspace, env=_environment(core_python),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 20
        while not (workspace / "ready").exists():
            assert process.poll() is None and time.monotonic() < deadline
            time.sleep(0.02)
        assert process.poll() is None
        process.kill()
    finally:
        if process.poll() is None:
            process.kill()
        (workspace / "lose-host").touch()
        process.communicate(timeout=10)
    assert process.returncode == -signal.SIGKILL
    # Wait for the host to exit without signalling a PID read from the workspace.
    with (workspace / "pending").open() as pending:
        fcntl.flock(pending, fcntl.LOCK_EX)
    key, = (workspace / "attempts").read_text().splitlines()
    journal = runtime / "goals" / GOAL / "turns" / f"{key.removeprefix('sha256:')}.json"
    before = json.loads(journal.read_text())
    assert before["host_attempt_count"] == 1 and "typed_result" not in before["completed_phases"]
    for flags in ([], ["--retry-failed-turn"]):
        response = json.loads(_run(core_python, [*args, "--resume-turn-key", key, *flags],
                                   workspace, expected=1).stdout)
        decision = response["recovery_decision"]
        assert decision["action"] == "blocked" and decision["reason"] == "host_outcome_unknown"
        assert decision["can_continue"] is False and decision["reinvoke_host"] is False
        assert json.loads(journal.read_text()) == before
        assert (workspace / "attempts").read_text().splitlines() == [key]
        assert _spends(runtime) == 0
        assert (workspace / "squares.json").exists() is effect
    selected = before["plan"]["work_contract"]["selected_todo"]["todo_id"]
    readback = _run(core_python, [*args[:args.index("turn")], "todo", "list", "--goal-id", GOAL,
                                  "--todo-id", selected], workspace)
    assert json.loads(readback.stdout)["todo"]["status"] == "open"
    fresh = json.loads(_run(core_python, [*args, "--turn-instance-id", "new-after-loss"], workspace, expected=1).stdout)
    assert fresh["resume_turn_instance_id"] == "original-loss"
    assert fresh["unsettled_host_turn_recovery"]["prior_turn_instance_id"] == "original-loss"
    assert not any(fresh["effects"].values())
    assert (workspace / "attempts").read_text().splitlines() == [key]
    assert _spends(runtime) == 0
