"""Tests for the unified HostHarnessCapabilities contract and flagship hosts."""

from __future__ import annotations

from argparse import Namespace
import ast
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
import importlib
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import ModuleType
from typing import cast, get_args

import pytest

from loopx.hosts.capabilities import (
    BUILTIN_HOST_ADAPTER_MODULES,
    HOST_HARNESS_CAPABILITIES_SCHEMA_VERSION,
    HOST_HARNESS_CAPABILITY_FLAG_VALUES,
    HOST_INTEGRATION_TIER_VALUES,
    HostCapabilitiesRegistry,
    HostHarnessCapabilities,
    HostHarnessCapabilityFlag,
    HostIntegrationTier,
    get_host_capabilities,
    host_supports_capability,
    is_host_harness_capability_flag,
    is_host_integration_tier,
    list_host_capabilities,
    register_host_capabilities,
    validate_host_harness_capabilities,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TS_CONTRACT_PATH = (
    REPO_ROOT / "loopx" / "control_plane" / "hosts" / "host_harness_capabilities.ts"
)
PY_CONTRACT_PATH = REPO_ROOT / "loopx" / "hosts" / "capabilities.py"
PY_CODEX_CAPABILITIES_PATH = REPO_ROOT / "loopx" / "hosts" / "codex_capabilities.py"


def _load_ts_contract_snapshot() -> dict[str, object]:
    script = (
        f'import * as contract from {json.dumps(TS_CONTRACT_PATH.as_uri())};\n'
        "console.log(JSON.stringify({\n"
        "  schema_version: contract.HOST_HARNESS_CAPABILITIES_SCHEMA_VERSION,\n"
        "  tiers: contract.HOST_INTEGRATION_TIERS,\n"
        "  flags: contract.HOST_HARNESS_CAPABILITY_FLAGS,\n"
        "  canonical: contract.listHostCapabilities(),\n"
        "}));\n"
    )
    completed = subprocess.run(
        [
            "node",
            "--no-warnings",
            "--experimental-strip-types",
            "--input-type=module",
            "-e",
            script,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    payload = json.loads(completed.stdout)
    assert isinstance(payload, dict)
    return cast(dict[str, object], payload)


def test_python_mirror_contains_zero_any() -> None:
    for path in (PY_CONTRACT_PATH, PY_CODEX_CAPABILITIES_PATH):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        any_names = [
            node.lineno
            for node in ast.walk(tree)
            if (isinstance(node, ast.Name) and node.id == "Any")
            or (isinstance(node, ast.Attribute) and node.attr == "Any")
            or (
                isinstance(node, ast.ImportFrom)
                and any(alias.name == "Any" for alias in node.names)
            )
        ]
        assert not any_names, f"unexpected Any references in {path}: {any_names}"


def test_python_and_typescript_vocabulary_and_canonical_descriptors_match() -> None:
    snapshot = _load_ts_contract_snapshot()
    assert snapshot["schema_version"] == HOST_HARNESS_CAPABILITIES_SCHEMA_VERSION
    raw_tiers = snapshot["tiers"]
    raw_flags = snapshot["flags"]
    assert isinstance(raw_tiers, list)
    assert isinstance(raw_flags, list)
    assert tuple(raw_tiers) == HOST_INTEGRATION_TIER_VALUES
    assert tuple(raw_tiers) == get_args(HostIntegrationTier)
    assert tuple(raw_flags) == HOST_HARNESS_CAPABILITY_FLAG_VALUES
    assert tuple(raw_flags) == get_args(HostHarnessCapabilityFlag)

    py_descriptors = [entry.to_dict() for entry in list_host_capabilities()]
    assert snapshot["canonical"] == py_descriptors


def test_only_the_builtin_adapter_selects_the_ordinary_session_file(monkeypatch):
    from dataclasses import replace
    from loopx.hosts import capabilities
    from loopx.hosts.capabilities import DEFAULT_NATIVE_SESSION_FILE, builtin_native_session_file
    from loopx.hosts.dsh_capabilities import DSH_HOST_CAPABILITIES, DSH_SDK_SESSION_FILE

    registry = HostCapabilitiesRegistry(builtin_modules={})
    registry.register(replace(DSH_HOST_CAPABILITIES, ordinary_session_file=DEFAULT_NATIVE_SESSION_FILE))
    monkeypatch.setattr(capabilities, "DEFAULT_HOST_CAPABILITIES_REGISTRY", registry)
    assert get_host_capabilities("dsh").ordinary_session_file is DEFAULT_NATIVE_SESSION_FILE
    assert builtin_native_session_file("dsh") is DSH_SDK_SESSION_FILE
    assert builtin_native_session_file("dsh", managed_operation=True) is DEFAULT_NATIVE_SESSION_FILE
    assert builtin_native_session_file("codex-cli") is DEFAULT_NATIVE_SESSION_FILE
    assert builtin_native_session_file("unregistered") is DEFAULT_NATIVE_SESSION_FILE
    portable = DSH_HOST_CAPABILITIES.to_dict()
    assert "ordinary_session_file" not in portable
    with pytest.raises(ValueError, match="unsupported host harness capabilities fields"):
        validate_host_harness_capabilities({**portable, "ordinary_session_file": ".other.json"})


def test_only_builtin_turn_storage_owners_can_read_and_write_native_records(tmp_path, monkeypatch):
    from dataclasses import replace
    from loopx.control_plane.turn_driver.codex_sessions import (
        _store_codex_cli_session,
        select_codex_cli_session,
    )
    from loopx.hosts import capabilities
    from loopx.hosts.dsh_capabilities import DSH_HOST_CAPABILITIES

    lineage = {"goal_id": "goal", "agent_id": "agent", "todo_id": "todo"}
    registry = HostCapabilitiesRegistry(builtin_modules={})
    registry.register(replace(DSH_HOST_CAPABILITIES, native_session_schema="untrusted_record"))
    registry.register(replace(
        DSH_HOST_CAPABILITIES, host_id="external",
        ordinary_session_file=capabilities.DEFAULT_NATIVE_SESSION_FILE,
        native_session_schema="untrusted_record",
    ))
    monkeypatch.setattr(capabilities, "DEFAULT_HOST_CAPABILITIES_REGISTRY", registry)

    for host, expected in (("codex-cli", "loopx_codex_cli_session_v1"), ("dsh", "loopx_managed_cli_session_v1")):
        root = tmp_path / host
        layout = capabilities.builtin_native_session_file(host)
        saved = _store_codex_cli_session(root, lineage=lineage, host=host, session_file=layout,
                                         session_id="session", session_profile_digest="a" * 64)
        assert saved["schema_version"] == expected
        restored = select_codex_cli_session(root, lineage=lineage, host=host, session_file=layout)
        assert restored == saved

    for host in ("codex-app", "trae", "external"):
        assert capabilities.builtin_native_session_schema(host) is None
        with pytest.raises(ValueError, match="unsupported managed session host"):
            _store_codex_cli_session(tmp_path / host, lineage=lineage, host=host, session_id="unowned")
        with pytest.raises(ValueError, match="unsupported managed session host"):
            select_codex_cli_session(tmp_path / host, lineage=lineage, host=host)
        assert not list((tmp_path / host).rglob("*.json"))
    portable = DSH_HOST_CAPABILITIES.to_dict()
    assert "native_session_schema" not in portable
    with pytest.raises(ValueError, match="unsupported host harness capabilities fields"):
        validate_host_harness_capabilities({**portable, "native_session_schema": "untrusted_record"})


def test_flagship_hosts_register_exact_shipped_capabilities() -> None:
    from loopx.hosts.agy import AGY_HOST_CAPABILITIES
    from loopx.hosts.agy.host_runtime import (
        AGY_HOST_CAPABILITIES as RUNTIME_AGY_HOST_CAPABILITIES,
    )
    from loopx.capabilities.native_chat.codex_adapter import (
        CODEX_APP_SERVER_HOST_CAPABILITIES as CHAT_ADAPTER_CODEX_APP_SERVER_CAPABILITIES,
    )
    from loopx.claude_goal_mode import CLAUDE_HOST_CAPABILITIES
    from loopx.codex_app_thread_activity import (
        CODEX_APP_HOST_CAPABILITIES as THREAD_ACTIVITY_CODEX_APP_CAPABILITIES,
    )
    from loopx.control_plane.turn_driver.codex_cli import (
        CODEX_CLI_HOST_CAPABILITIES as DRIVER_CODEX_CLI_CAPABILITIES,
    )
    from loopx.control_plane.turn_driver.codex_context import (
        CODEX_CLI_HOOKS_HOST_CAPABILITIES as CONTEXT_CODEX_CLI_HOOKS_CAPABILITIES,
        CONTEXT_LIFECYCLE_HOOKS,
    )
    from loopx.control_plane.turn_driver.codex_operation_host import (
        CODEX_APP_SERVER_HOST_CAPABILITIES as OPERATION_CODEX_APP_SERVER_CAPABILITIES,
    )
    from loopx.control_plane.turn_driver.semantic_unit_hook import (
        CODEX_CLI_HOOKS_HOST_CAPABILITIES as SEMANTIC_HOOK_CODEX_CLI_HOOKS_CAPABILITIES,
    )
    from loopx.hosts.dsh import DSH_HOST_CAPABILITIES
    from loopx.hosts.dsh.turn_host_adapter import (
        DSH_HOST_CAPABILITIES as ADAPTER_DSH_HOST_CAPABILITIES,
    )
    from loopx.host_loop_activation import (
        CODEX_APP_HOST_CAPABILITIES as ACTIVATION_CODEX_APP_CAPABILITIES,
    )
    from loopx.hosts.codex_capabilities import (
        CODEX_APP_HOST_CAPABILITIES,
        CODEX_APP_SERVER_HOST_CAPABILITIES,
        CODEX_CLI_HOST_CAPABILITIES,
        CODEX_CLI_HOOKS_HOST_CAPABILITIES,
    )

    assert AGY_HOST_CAPABILITIES is RUNTIME_AGY_HOST_CAPABILITIES
    assert DSH_HOST_CAPABILITIES is ADAPTER_DSH_HOST_CAPABILITIES
    assert CODEX_APP_HOST_CAPABILITIES is THREAD_ACTIVITY_CODEX_APP_CAPABILITIES
    assert CODEX_APP_HOST_CAPABILITIES is ACTIVATION_CODEX_APP_CAPABILITIES
    assert CODEX_APP_SERVER_HOST_CAPABILITIES is OPERATION_CODEX_APP_SERVER_CAPABILITIES
    assert CODEX_APP_SERVER_HOST_CAPABILITIES is CHAT_ADAPTER_CODEX_APP_SERVER_CAPABILITIES
    assert CODEX_CLI_HOST_CAPABILITIES is DRIVER_CODEX_CLI_CAPABILITIES
    assert CODEX_CLI_HOOKS_HOST_CAPABILITIES is CONTEXT_CODEX_CLI_HOOKS_CAPABILITIES
    assert CODEX_CLI_HOOKS_HOST_CAPABILITIES is SEMANTIC_HOOK_CODEX_CLI_HOOKS_CAPABILITIES

    assert get_host_capabilities("agy") == AGY_HOST_CAPABILITIES
    assert get_host_capabilities("claude") == CLAUDE_HOST_CAPABILITIES
    assert get_host_capabilities("codex-app") == CODEX_APP_HOST_CAPABILITIES
    assert get_host_capabilities("codex-app-server") == CODEX_APP_SERVER_HOST_CAPABILITIES
    assert get_host_capabilities("codex-cli") == CODEX_CLI_HOST_CAPABILITIES
    assert get_host_capabilities("codex-cli-hooks") == CODEX_CLI_HOOKS_HOST_CAPABILITIES
    assert get_host_capabilities("dsh") == DSH_HOST_CAPABILITIES

    assert AGY_HOST_CAPABILITIES.integration_tier == "orchestrated_app"
    assert AGY_HOST_CAPABILITIES.supported_capabilities == ("session_identity_binding",)
    assert AGY_HOST_CAPABILITIES.hook_events == ("Stop",)
    assert AGY_HOST_CAPABILITIES.native_goal_primitive is True
    assert AGY_HOST_CAPABILITIES.native_scheduler_primitive is True

    assert CLAUDE_HOST_CAPABILITIES.integration_tier == "boundary_cli"
    assert CLAUDE_HOST_CAPABILITIES.supported_capabilities == ("verifier_hook",)
    assert CLAUDE_HOST_CAPABILITIES.hook_events == ("PreToolUse",)
    assert CLAUDE_HOST_CAPABILITIES.native_goal_primitive is False
    assert CLAUDE_HOST_CAPABILITIES.native_scheduler_primitive is True

    assert CODEX_APP_HOST_CAPABILITIES.integration_tier == "orchestrated_app"
    assert CODEX_APP_HOST_CAPABILITIES.supported_capabilities == (
        "local_file_pointer_read", "session_identity_binding", "delta_captured_file",
    )
    assert CODEX_APP_HOST_CAPABILITIES.hook_events == ()
    assert CODEX_APP_HOST_CAPABILITIES.requires_utf8_stdio is True
    assert CODEX_APP_HOST_CAPABILITIES.native_goal_primitive is False
    assert CODEX_APP_HOST_CAPABILITIES.native_scheduler_primitive is True

    assert CODEX_APP_SERVER_HOST_CAPABILITIES.integration_tier == "orchestrated_app"
    assert CODEX_APP_SERVER_HOST_CAPABILITIES.supported_capabilities == (
        "session_fork",
        "managed_thread_resume",
        "session_identity_binding",
    )
    assert CODEX_APP_SERVER_HOST_CAPABILITIES.hook_events == ()
    assert CODEX_APP_SERVER_HOST_CAPABILITIES.requires_utf8_stdio is True
    assert CODEX_APP_SERVER_HOST_CAPABILITIES.native_goal_primitive is False
    assert CODEX_APP_SERVER_HOST_CAPABILITIES.native_scheduler_primitive is False

    assert CODEX_CLI_HOST_CAPABILITIES.integration_tier == "boundary_cli"
    assert CODEX_CLI_HOST_CAPABILITIES.supported_capabilities == (
        "epoch_reset",
        "quiet_turn",
        "managed_thread_resume",
        "local_file_pointer_read",
        "session_identity_binding",
    )
    assert CODEX_CLI_HOST_CAPABILITIES.hook_events == ()
    assert CODEX_CLI_HOST_CAPABILITIES.requires_utf8_stdio is True
    assert CODEX_CLI_HOST_CAPABILITIES.native_goal_primitive is False
    assert CODEX_CLI_HOST_CAPABILITIES.native_scheduler_primitive is False

    assert CODEX_CLI_HOOKS_HOST_CAPABILITIES.integration_tier == "boundary_cli"
    assert CODEX_CLI_HOOKS_HOST_CAPABILITIES.supported_capabilities == (
        "epoch_reset",
        "fold_and_prefetch",
        "quiet_turn",
        "compact_hook",
        "local_file_pointer_read",
        "session_identity_binding",
        "delta_lifecycle_hook",
    )
    assert CODEX_CLI_HOOKS_HOST_CAPABILITIES.hook_events == CONTEXT_LIFECYCLE_HOOKS
    assert "Stop" not in CODEX_CLI_HOOKS_HOST_CAPABILITIES.hook_events
    assert CODEX_CLI_HOOKS_HOST_CAPABILITIES.requires_utf8_stdio is True
    assert CODEX_CLI_HOOKS_HOST_CAPABILITIES.native_goal_primitive is False
    assert CODEX_CLI_HOOKS_HOST_CAPABILITIES.native_scheduler_primitive is False

    assert DSH_HOST_CAPABILITIES.integration_tier == "in_tree_codesigned"
    assert DSH_HOST_CAPABILITIES.supported_capabilities == (
        "local_file_pointer_read", "session_identity_binding",
    )
    assert DSH_HOST_CAPABILITIES.hook_events == ()
    assert DSH_HOST_CAPABILITIES.native_goal_primitive is False
    assert DSH_HOST_CAPABILITIES.native_scheduler_primitive is False

    assert host_supports_capability("claude", "verifier_hook") is True
    assert host_supports_capability("claude", "compact_hook") is False
    assert host_supports_capability("codex-app", "native_context_budget") is False
    assert host_supports_capability("codex-app-server", "session_fork") is True
    assert host_supports_capability("codex-app-server", "managed_thread_resume") is True
    assert host_supports_capability("codex-cli", "epoch_reset") is True
    assert host_supports_capability("codex-cli", "fold_and_prefetch") is False
    assert host_supports_capability("codex-cli", "quiet_turn") is True
    assert host_supports_capability("codex-cli", "managed_thread_resume") is True
    assert host_supports_capability("codex-cli", "compact_hook") is False
    assert host_supports_capability("codex-cli-hooks", "fold_and_prefetch") is True
    assert host_supports_capability("codex-cli-hooks", "compact_hook") is True
    assert host_supports_capability("codex-cli-hooks", "verifier_hook") is False
    assert [
        entry.host_id for entry in list_host_capabilities(capability="fold_and_prefetch")
    ] == ["codex-cli-hooks"]
    assert host_supports_capability("dsh", "native_context_budget") is False
    assert host_supports_capability("dsh", "managed_thread_resume") is False
    assert host_supports_capability("agy", "quiet_turn") is False
    assert [entry.host_id for entry in list_host_capabilities()] == [
        "agy",
        "antigravity-app",
        "claude",
        "codex-app",
        "codex-app-server",
        "codex-cli",
        "codex-cli-hooks",
        "dsh",
        "trae-app",
    ]
    assert [
        entry.host_id for entry in list_host_capabilities(tier="boundary_cli")
    ] == ["claude", "codex-cli", "codex-cli-hooks"]
    assert [
        entry.host_id for entry in list_host_capabilities(tier="orchestrated_app")
    ] == ["agy", "antigravity-app", "codex-app", "codex-app-server", "trae-app"]
    assert [
        entry.host_id
        for entry in list_host_capabilities(tier="in_tree_codesigned")
    ] == ["dsh"]
    assert [
        entry.host_id
        for entry in list_host_capabilities(capability="native_context_budget")
    ] == []
    isolated = HostCapabilitiesRegistry(builtin_modules=BUILTIN_HOST_ADAPTER_MODULES)
    assert [entry.host_id for entry in isolated.list()] == [
        "agy",
        "antigravity-app",
        "claude",
        "codex-app",
        "codex-app-server",
        "codex-cli",
        "codex-cli-hooks",
        "dsh",
        "trae-app",
    ]
    assert isolated.get("codex-cli") == CODEX_CLI_HOST_CAPABILITIES
    assert isolated.get("codex-cli-hooks") == CODEX_CLI_HOOKS_HOST_CAPABILITIES
    assert isolated.get("codex-app") == CODEX_APP_HOST_CAPABILITIES
    assert isolated.get("codex-app-server") == CODEX_APP_SERVER_HOST_CAPABILITIES


def test_runtime_aliases_keep_file_and_hook_continuity_independent() -> None:
    antigravity = get_host_capabilities("antigravity_app")
    assert antigravity is not None and antigravity.host_id == "antigravity-app"
    trae = get_host_capabilities("trae_app")
    assert trae is not None and trae.host_id == "trae-app"
    assert get_host_capabilities("claude-code") == get_host_capabilities("claude")
    assert host_supports_capability("codex_app", "delta_captured_file") is True
    assert host_supports_capability("codex_app", "delta_lifecycle_hook") is False
    assert host_supports_capability("codex-cli-hooks", "delta_lifecycle_hook") is True
    assert host_supports_capability("codex-cli-hooks", "delta_captured_file") is False
    assert host_supports_capability("trae_app", "session_identity_binding") is True
    assert host_supports_capability("trae_app", "delta_captured_file") is False
    assert get_host_capabilities("codex-app-ssh") is None


def test_legacy_descriptor_round_trips_and_rejects_v1_capabilities() -> None:
    claude = get_host_capabilities("claude")
    assert claude is not None
    legacy = {**claude.to_dict(), "schema_version": "loopx_host_harness_capabilities_v0"}
    assert validate_host_harness_capabilities(legacy).to_dict() == legacy
    with pytest.raises(ValueError, match="require a v1 descriptor"):
        validate_host_harness_capabilities({
            **legacy, "supported_capabilities": ["session_identity_binding"],
        })
    with pytest.raises(ValueError, match="require non-empty hook_events"):
        validate_host_harness_capabilities({
            **claude.to_dict(), "supported_capabilities": ["delta_lifecycle_hook"], "hook_events": [],
        })


def test_capabilities_lookup_loads_flagship_adapters_lazily_without_cold_import_leak() -> None:
    script = """
import sys
from loopx.hosts.capabilities import get_host_capabilities
assert 'loopx.hosts.agy' not in sys.modules
assert 'loopx.hosts.agy.host_runtime' not in sys.modules
assert 'loopx.hosts.dsh.turn_host_adapter' not in sys.modules
assert 'loopx.claude_goal_mode' not in sys.modules
assert 'loopx.hosts.codex_capabilities' not in sys.modules
agy = get_host_capabilities('agy')
assert agy is not None and agy.integration_tier == 'orchestrated_app'
assert 'loopx.hosts.agy' in sys.modules
assert 'loopx.hosts.agy.host_runtime' not in sys.modules
assert 'loopx.hosts.dsh.turn_host_adapter' not in sys.modules
assert 'loopx.hosts.codex_capabilities' not in sys.modules
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_dsh_capability_lookup_leaves_execution_unloaded() -> None:
    script = """
import sys
from loopx.hosts.capabilities import get_host_capabilities

descriptor = get_host_capabilities("dsh")
assert descriptor is not None and descriptor.supports("session_identity_binding")
assert "loopx.hosts.dsh" not in sys.modules
assert "loopx.control_plane.turn_driver.driver" not in sys.modules
assert "loopx.control_plane.quota.turn_envelope" not in sys.modules

from loopx.hosts.dsh import DSH_HOST_CAPABILITIES
from loopx.hosts.dsh.turn_host_adapter import DSH_HOST_CAPABILITIES as adapter_descriptor
assert descriptor is DSH_HOST_CAPABILITIES is adapter_descriptor
"""
    subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT, check=True)


def test_codex_capabilities_lookup_avoids_heavy_runtime_imports() -> None:
    script = """
import sys
sys.path.insert(0, sys.argv[1])
from loopx.hosts.capabilities import get_host_capabilities, host_supports_capability

heavy_modules = (
    'loopx.hosts.codex_capabilities',
    'loopx.control_plane.turn_driver.codex_cli',
    'loopx.control_plane.turn_driver.codex_context',
    'loopx.control_plane.turn_driver.semantic_unit_hook',
    'loopx.control_plane.turn_driver.codex_operation_host',
    'loopx.codex_app_thread_activity',
    'loopx.host_loop_activation',
    'loopx.capabilities.native_chat.codex_adapter',
    'loopx.cli',
    'loopx.chat',
    'sqlite3',
    'subprocess',
)
for mod in heavy_modules:
    assert mod not in sys.modules, f"cold import leaked {mod}"

codex_cli = get_host_capabilities('codex-cli')
codex_hooks = get_host_capabilities('codex-cli-hooks')
codex_app = get_host_capabilities('codex-app')
codex_app_server = get_host_capabilities('codex-app-server')
assert codex_cli is not None and codex_cli.integration_tier == 'boundary_cli'
assert codex_hooks is not None and codex_hooks.hook_events == (
    'SessionStart', 'PreCompact', 'PostCompact', 'PostToolUse', 'Interrupt'
)
assert codex_app is not None and codex_app.native_scheduler_primitive is True
assert codex_app_server is not None and codex_app_server.native_scheduler_primitive is False
assert host_supports_capability('codex-app-server', 'session_fork') is True
assert 'loopx.hosts.codex_capabilities' in sys.modules
for mod in heavy_modules[1:]:
    assert mod not in sys.modules, f"codex descriptor lookup pulled heavy module {mod}"
assert 'loopx.hosts.agy' not in sys.modules
assert 'loopx.claude_goal_mode' not in sys.modules
assert 'loopx.hosts.dsh.turn_host_adapter' not in sys.modules
"""
    # Subprocess coverage imports sqlite3 from a site hook before this cold probe starts.
    completed = subprocess.run(
        [sys.executable, "-I", "-S", "-c", script, str(REPO_ROOT)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_concurrent_shared_codex_module_lookup_avoids_deadlock() -> None:
    script = """
from concurrent.futures import ThreadPoolExecutor
from loopx.hosts.capabilities import get_host_capabilities

targets = ('codex-app', 'codex-app-server', 'codex-cli', 'codex-cli-hooks') * 4
with ThreadPoolExecutor(max_workers=8) as pool:
    results = list(pool.map(get_host_capabilities, targets))
assert [item.host_id for item in results if item is not None] == list(targets)
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_importing_agy_package_registers_capabilities_without_loading_host_runtime() -> None:
    script = """
import sys
import loopx.hosts.agy as agy_pkg
from loopx.hosts.capabilities import get_host_capabilities

assert 'loopx.hosts.agy.host_runtime' not in sys.modules
assert get_host_capabilities('agy') is agy_pkg.AGY_HOST_CAPABILITIES
assert 'loopx.hosts.agy.host_runtime' not in sys.modules
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_default_registry_enforces_builtin_conflict_in_both_orders_preserving_laziness() -> None:
    cold_conflict_script = """
import sys
import pytest
from loopx.hosts.capabilities import (
    HostHarnessCapabilities,
    get_host_capabilities,
    register_host_capabilities,
)

conflicting_claude = HostHarnessCapabilities(
    host_id='claude',
    integration_tier='boundary_cli',
    adapter_module='loopx.claude_goal_mode',
    supported_capabilities=('verifier_hook',),
    hook_events=('PreToolUse',),
    requires_utf8_stdio=True,
    native_goal_primitive=False,
    native_scheduler_primitive=True,
    description='Unauthorized description overwrite while cold.',
)
with pytest.raises(ValueError, match='conflicting host capabilities registration for claude'):
    register_host_capabilities(conflicting_claude)

assert 'loopx.claude_goal_mode' in sys.modules
assert 'loopx.hosts.agy' not in sys.modules
assert 'loopx.hosts.agy.host_runtime' not in sys.modules
assert 'loopx.hosts.dsh.turn_host_adapter' not in sys.modules

import loopx.claude_goal_mode as claude_mod
assert get_host_capabilities('claude') == claude_mod.CLAUDE_HOST_CAPABILITIES
assert register_host_capabilities(claude_mod.CLAUDE_HOST_CAPABILITIES) == claude_mod.CLAUDE_HOST_CAPABILITIES
"""
    cold_replace_script = """
import sys
from loopx.hosts.capabilities import (
    HostHarnessCapabilities,
    get_host_capabilities,
    register_host_capabilities,
)

override_claude = HostHarnessCapabilities(
    host_id='claude',
    integration_tier='boundary_cli',
    adapter_module='loopx.claude_goal_mode',
    supported_capabilities=('verifier_hook',),
    hook_events=('PreToolUse',),
    requires_utf8_stdio=True,
    native_goal_primitive=False,
    native_scheduler_primitive=True,
    description='Explicit cold override.',
)
registered = register_host_capabilities(override_claude, replace=True)
assert registered == override_claude
assert 'loopx.hosts.agy' not in sys.modules
assert 'loopx.hosts.agy.host_runtime' not in sys.modules
assert 'loopx.hosts.dsh.turn_host_adapter' not in sys.modules

import loopx.claude_goal_mode as claude_mod
assert claude_mod.CLAUDE_HOST_CAPABILITIES != override_claude
assert get_host_capabilities('claude') == override_claude
"""
    lookup_then_register_script = """
import sys
import pytest
from loopx.hosts.capabilities import (
    HostHarnessCapabilities,
    get_host_capabilities,
    register_host_capabilities,
)

authoritative = get_host_capabilities('claude')
assert authoritative is not None
conflicting_claude = HostHarnessCapabilities(
    host_id='claude',
    integration_tier='boundary_cli',
    adapter_module='loopx.claude_goal_mode',
    supported_capabilities=('verifier_hook',),
    hook_events=('PreToolUse',),
    requires_utf8_stdio=True,
    native_goal_primitive=False,
    native_scheduler_primitive=True,
    description='Unauthorized overwrite after lookup.',
)
with pytest.raises(ValueError, match='conflicting host capabilities registration for claude'):
    register_host_capabilities(conflicting_claude)
assert get_host_capabilities('claude') == authoritative
assert register_host_capabilities(authoritative) == authoritative
replaced = register_host_capabilities(conflicting_claude, replace=True)
assert get_host_capabilities('claude') == replaced
assert 'loopx.hosts.agy' not in sys.modules
assert 'loopx.hosts.agy.host_runtime' not in sys.modules
assert 'loopx.hosts.dsh.turn_host_adapter' not in sys.modules
"""
    for script in (
        cold_conflict_script,
        cold_replace_script,
        lookup_then_register_script,
    ):
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr


def test_concurrent_first_builtin_load_blocks_conflict_without_blocking_other_builtins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    builtin_claude = HostHarnessCapabilities(
        host_id="claude",
        integration_tier="boundary_cli",
        adapter_module="loopx.claude_goal_mode",
        supported_capabilities=("verifier_hook",),
        hook_events=("PreToolUse",),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=True,
        description="Authoritative built-in claude descriptor.",
    )
    builtin_dsh = HostHarnessCapabilities(
        host_id="dsh",
        integration_tier="in_tree_codesigned",
        adapter_module="loopx.hosts.dsh",
        supported_capabilities=("native_context_budget",),
        hook_events=(),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=False,
        description="Authoritative built-in dsh descriptor.",
    )
    conflicting_claude = HostHarnessCapabilities(
        host_id="claude",
        integration_tier="boundary_cli",
        adapter_module="loopx.claude_goal_mode",
        supported_capabilities=("verifier_hook",),
        hook_events=("PreToolUse",),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=True,
        description="Conflicting concurrent overwrite.",
    )
    registry = HostCapabilitiesRegistry(
        builtin_modules={
            "claude": "fake.builtin_claude",
            "dsh": "fake.builtin_dsh",
        }
    )

    claude_import_started = threading.Event()
    release_claude_import = threading.Event()
    real_import_module = importlib.import_module

    def fake_import_module(name: str, package: str | None = None) -> ModuleType:
        if name == "fake.builtin_claude":
            claude_import_started.set()
            assert release_claude_import.wait(timeout=5.0)
            registry.register(builtin_claude)
            return ModuleType(name)
        if name == "fake.builtin_dsh":
            registry.register(builtin_dsh)
            return ModuleType(name)
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", fake_import_module)

    with ThreadPoolExecutor(max_workers=3) as pool:
        claude_future = pool.submit(registry.get, "claude")
        assert claude_import_started.wait(timeout=5.0)

        conflict_entered = threading.Event()

        def attempt_conflict() -> HostHarnessCapabilities:
            conflict_entered.set()
            return registry.register(conflicting_claude, replace=False)

        conflict_future = pool.submit(attempt_conflict)
        assert conflict_entered.wait(timeout=5.0)
        # Another built-in host must load cleanly without waiting on claude's import lock.
        dsh_future = pool.submit(registry.get, "dsh")
        assert dsh_future.result(timeout=5.0) == builtin_dsh
        time.sleep(0.02)
        assert not conflict_future.done()

        release_claude_import.set()
        assert claude_future.result(timeout=5.0) == builtin_claude
        with pytest.raises(
            ValueError,
            match="conflicting host capabilities registration for claude",
        ):
            conflict_future.result(timeout=5.0)

    assert registry.get("claude") == builtin_claude


def test_real_direct_module_import_and_concurrent_lookup_register_avoid_abba_deadlock() -> None:
    script = """
import importlib
import importlib.abc
import importlib.machinery
import sys
import threading
import time

from loopx.hosts.capabilities import (
    HostHarnessCapabilities,
    get_host_capabilities,
    register_host_capabilities,
)

entered_barrier = threading.Event()
release_barrier = threading.Event()
t2_started = threading.Event()
t3_started = threading.Event()

class _PauseBeforeDshRegistrationLoader(importlib.abc.Loader):
    def __init__(self, wrapped):
        self._wrapped = wrapped

    def create_module(self, spec):
        if hasattr(self._wrapped, "create_module"):
            return self._wrapped.create_module(spec)
        return None

    def exec_module(self, module):
        self._wrapped.exec_module(module)
        entered_barrier.set()
        assert release_barrier.wait(timeout=5.0), "import barrier timed out"

class _PauseFailureMapFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname != "loopx.hosts.dsh.host_failure_map":
            return None
        sys.meta_path.remove(self)
        spec = importlib.machinery.PathFinder.find_spec(fullname, path, target)
        assert spec is not None and spec.loader is not None
        spec.loader = _PauseBeforeDshRegistrationLoader(spec.loader)
        return spec

sys.meta_path.insert(0, _PauseFailureMapFinder())

conflicting_dsh = HostHarnessCapabilities(
    host_id="dsh",
    integration_tier="in_tree_codesigned",
    adapter_module="loopx.hosts.dsh",
    supported_capabilities=("native_context_budget",),
    hook_events=(),
    requires_utf8_stdio=True,
    native_goal_primitive=False,
    native_scheduler_primitive=False,
    description="Concurrent conflicting dsh override during direct import.",
)

t1_error = None
t2_result = None
t2_error = None
t3_error = None

def run_direct_import() -> None:
    global t1_error
    try:
        importlib.import_module("loopx.hosts.dsh.turn_host_adapter")
    except BaseException as exc:  # pragma: no cover
        t1_error = exc

def run_concurrent_lookup() -> None:
    global t2_result, t2_error
    t2_started.set()
    try:
        t2_result = get_host_capabilities("dsh")
    except BaseException as exc:  # pragma: no cover
        t2_error = exc

def run_concurrent_conflict_register() -> None:
    global t3_error
    t3_started.set()
    try:
        register_host_capabilities(conflicting_dsh, replace=False)
    except BaseException as exc:
        t3_error = exc

t1 = threading.Thread(target=run_direct_import, daemon=True)
t2 = threading.Thread(target=run_concurrent_lookup, daemon=True)
t3 = threading.Thread(target=run_concurrent_conflict_register, daemon=True)

t1.start()
assert entered_barrier.wait(timeout=5.0), "direct import did not reach barrier"
t2.start()
t3.start()
assert t2_started.wait(timeout=5.0)
assert t3_started.wait(timeout=5.0)
time.sleep(0.05)
release_barrier.set()

t1.join(timeout=5.0)
t2.join(timeout=5.0)
t3.join(timeout=5.0)
assert not t1.is_alive() and not t2.is_alive() and not t3.is_alive(), "ABBA deadlock detected"
assert t1_error is None, repr(t1_error)
assert t2_error is None, repr(t2_error)

import loopx.hosts.dsh.turn_host_adapter as turn_adapter
assert t2_result == turn_adapter.DSH_HOST_CAPABILITIES
assert get_host_capabilities("dsh") == turn_adapter.DSH_HOST_CAPABILITIES
assert isinstance(t3_error, ValueError), repr(t3_error)
assert "conflicting host capabilities registration for dsh" in str(t3_error)
assert "loopx.hosts.agy" not in sys.modules
assert "loopx.hosts.agy.host_runtime" not in sys.modules
assert "loopx.claude_goal_mode" not in sys.modules
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


def test_list_ascii_host_id_ordering_matches_typescript() -> None:
    input_ids = ["az", "a_b", "a-b", "a0b", "ab"]
    descriptors = [
        HostHarnessCapabilities(
            host_id=host_id,
            integration_tier="in_tree_codesigned",
            adapter_module="loopx.hosts.sample",
            supported_capabilities=("quiet_turn",),
            hook_events=(),
            requires_utf8_stdio=True,
            native_goal_primitive=False,
            native_scheduler_primitive=False,
            description=f"Descriptor for {host_id}",
        )
        for host_id in input_ids
    ]
    py_registry = HostCapabilitiesRegistry(descriptors)
    expected_order = ["a-b", "a0b", "a_b", "ab", "az"]
    assert [entry.host_id for entry in py_registry.list()] == expected_order
    assert [
        entry.host_id for entry in py_registry.list(tier="in_tree_codesigned")
    ] == expected_order
    assert [
        entry.host_id for entry in py_registry.list(capability="quiet_turn")
    ] == expected_order
    assert [
        entry.host_id
        for entry in py_registry.list(
            tier="in_tree_codesigned", capability="quiet_turn"
        )
    ] == expected_order

    ts_list_probe = subprocess.run(
        [
            "node",
            "--no-warnings",
            "--experimental-strip-types",
            "--input-type=module",
            "-e",
            (
                "import { createHostCapabilitiesRegistry, defineHostHarnessCapabilities, "
                "listHostCapabilities } from './loopx/control_plane/hosts/host_harness_capabilities.ts';\n"
                "const ids = JSON.parse(process.argv[1]);\n"
                "const registry = createHostCapabilitiesRegistry(ids.map((host_id) => "
                "defineHostHarnessCapabilities({ host_id, integration_tier: 'in_tree_codesigned', "
                "adapter_module: 'loopx.hosts.sample', supported_capabilities: ['quiet_turn'], "
                "hook_events: [], requires_utf8_stdio: true, native_goal_primitive: false, "
                "native_scheduler_primitive: false, description: `Descriptor for ${host_id}` })));\n"
                "console.log(JSON.stringify({\n"
                "  all: listHostCapabilities({ registry }).map((e) => e.host_id),\n"
                "  byTier: listHostCapabilities({ registry, tier: 'in_tree_codesigned' }).map((e) => e.host_id),\n"
                "  byCap: listHostCapabilities({ registry, capability: 'quiet_turn' }).map((e) => e.host_id),\n"
                "  byBoth: listHostCapabilities({ registry, tier: 'in_tree_codesigned', capability: 'quiet_turn' }).map((e) => e.host_id),\n"
                "}));\n"
            ),
            json.dumps(input_ids),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    ts_orders = json.loads(ts_list_probe.stdout)
    assert ts_orders == {
        "all": expected_order,
        "byTier": expected_order,
        "byCap": expected_order,
        "byBoth": expected_order,
    }


def test_negative_cases_and_invariant_validation() -> None:
    assert get_host_capabilities("nonexistent_host") is None
    assert host_supports_capability("nonexistent_host", "quiet_turn") is False
    assert is_host_integration_tier("boundary_cli") is True
    assert is_host_integration_tier("unknown_tier") is False
    assert is_host_harness_capability_flag("quiet_turn") is True
    assert is_host_harness_capability_flag("unknown_flag") is False

    isolated = HostCapabilitiesRegistry()
    assert get_host_capabilities("agy", registry=isolated) is None
    assert host_supports_capability("agy", "quiet_turn", registry=isolated) is False
    assert list_host_capabilities(registry=isolated) == ()

    with pytest.raises(ValueError, match="host_id"):
        get_host_capabilities("")
    with pytest.raises(ValueError, match="host_id"):
        get_host_capabilities("InvalidHost")
    with pytest.raises(ValueError, match="unsupported host harness capability flag"):
        host_supports_capability("claude", "invalid_flag")
    with pytest.raises(ValueError, match="unsupported host integration tier"):
        list_host_capabilities(tier="invalid_tier")
    with pytest.raises(ValueError, match="unsupported host harness capability flag"):
        list_host_capabilities(capability="invalid_flag")

    valid = HostHarnessCapabilities(
        host_id="sample_host",
        integration_tier="in_tree_codesigned",
        adapter_module="loopx.hosts.sample",
        supported_capabilities=("native_context_budget", "quiet_turn"),
        hook_events=(),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=False,
        description="  Canonical sample host.  ",
    )
    assert valid.supported_capabilities == ("quiet_turn", "native_context_budget")
    assert valid.description == "Canonical sample host."
    assert valid.supports("quiet_turn") is True
    assert valid.supports("session_fork") is False

    with pytest.raises(FrozenInstanceError):
        valid.host_id = "mutated"  # type: ignore[misc]

    for invalid_kwargs in (
        {"schema_version": "wrong_schema"},
        {"host_id": "BadHost"},
        {"integration_tier": "custom_tier"},
        {"adapter_module": "loopx/bad/path"},
        {"supported_capabilities": ("quiet_turn", "quiet_turn")},
        {"supported_capabilities": ("bogus_flag",)},
        {"supported_capabilities": ("compact_hook",), "hook_events": ()},
        {"supported_capabilities": ("verifier_hook",), "hook_events": ()},
        {"hook_events": ("Stop", "Stop")},
        {"requires_utf8_stdio": "yes"},
        {"description": "   "},
    ):
        payload = valid.to_dict()
        payload.update(invalid_kwargs)
        with pytest.raises(ValueError):
            validate_host_harness_capabilities(payload)

    with pytest.raises(ValueError, match="unsupported host harness capabilities fields"):
        validate_host_harness_capabilities({**valid.to_dict(), "unexpected": 1})

    missing = valid.to_dict()
    missing.pop("description")
    with pytest.raises(ValueError, match="missing host harness capabilities fields"):
        validate_host_harness_capabilities(missing)

    for accepted in ("a" * 512, "😀" * 256, "😀" * 257, "😀" * 512):
        validated = validate_host_harness_capabilities(
            {**valid.to_dict(), "description": accepted}
        )
        assert validated.description == accepted
    for rejected in ("a" * 513, "😀" * 513):
        with pytest.raises(
            ValueError, match="description exceeds 512 Unicode code points"
        ):
            validate_host_harness_capabilities(
                {**valid.to_dict(), "description": rejected}
            )

    for empty_trimmed in ("\u0085", "\ufeff", "\u0085 \ufeff\u00a0\u3000"):
        with pytest.raises(
            ValueError, match="description must be a non-empty string"
        ):
            validate_host_harness_capabilities(
                {**valid.to_dict(), "description": empty_trimmed}
            )
    for raw_desc, expected_desc in (
        ("\u0085" + ("a" * 512) + "\u0085", "a" * 512),
        ("\ufeff" + ("a" * 512) + "\ufeff", "a" * 512),
        ("\u001c", "\u001c"),
        ("\u0085\ufeff\u2003ok\u202f\ufeff\u0085", "ok"),
    ):
        validated = validate_host_harness_capabilities(
            {**valid.to_dict(), "description": raw_desc}
        )
        assert validated.description == expected_desc
        constructed = HostHarnessCapabilities(
            host_id="sample_host",
            integration_tier="in_tree_codesigned",
            adapter_module="loopx.hosts.sample",
            supported_capabilities=("native_context_budget", "quiet_turn"),
            hook_events=(),
            requires_utf8_stdio=True,
            native_goal_primitive=False,
            native_scheduler_primitive=False,
            description=raw_desc,
        )
        assert constructed.description == expected_desc
    with pytest.raises(
        ValueError, match="description exceeds 512 Unicode code points"
    ):
        validate_host_harness_capabilities(
            {**valid.to_dict(), "description": "\u0085" + ("a" * 513) + "\ufeff"}
        )

    ts_probe_cases = [
        "\u0085",
        "\ufeff",
        "\u0085" + ("a" * 512) + "\u0085",
        "\ufeff" + ("a" * 512) + "\ufeff",
        "\u0085" + ("a" * 513) + "\ufeff",
        "\u001c",
        "😀" * 257,
        "😀" * 513,
    ]
    ts_probe = subprocess.run(
        [
            "node",
            "--no-warnings",
            "--experimental-strip-types",
            "--input-type=module",
            "-e",
            (
                "import { validateHostHarnessCapabilities } from "
                "'./loopx/control_plane/hosts/host_harness_capabilities.ts';\n"
                "const cases = JSON.parse(process.argv[1]);\n"
                "const base = {schema_version: 'loopx_host_harness_capabilities_v0', "
                "host_id: 'sample_host', integration_tier: 'in_tree_codesigned', "
                "adapter_module: 'loopx.hosts.sample', supported_capabilities: [], "
                "hook_events: [], requires_utf8_stdio: true, native_goal_primitive: false, "
                "native_scheduler_primitive: false};\n"
                "console.log(JSON.stringify(cases.map((description) => {\n"
                "  try { return { ok: true, description: validateHostHarnessCapabilities({ ...base, description }).description }; }\n"
                "  catch (err) { return { ok: false, message: err instanceof Error ? err.message : String(err) }; }\n"
                "})));\n"
            ),
            json.dumps(ts_probe_cases, ensure_ascii=False),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    ts_outcomes = json.loads(ts_probe.stdout)
    py_outcomes: list[dict[str, object]] = []
    for raw_case in ts_probe_cases:
        try:
            py_desc = validate_host_harness_capabilities(
                {**valid.to_dict(), "supported_capabilities": (), "description": raw_case}
            ).description
            py_outcomes.append({"ok": True, "description": py_desc})
        except ValueError as exc:
            py_outcomes.append({"ok": False, "message": str(exc)})
    assert py_outcomes == ts_outcomes

    register_host_capabilities(valid, registry=isolated)
    assert register_host_capabilities(valid, registry=isolated) == valid
    conflicting = HostHarnessCapabilities(
        host_id="sample_host",
        integration_tier="in_tree_codesigned",
        adapter_module="loopx.hosts.sample",
        supported_capabilities=("quiet_turn",),
        hook_events=(),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=False,
        description="Conflicting capability set.",
    )
    with pytest.raises(ValueError, match="conflicting host capabilities registration"):
        register_host_capabilities(conflicting, registry=isolated)
    replaced = register_host_capabilities(
        conflicting, registry=isolated, replace=True
    )
    assert get_host_capabilities("sample_host", registry=isolated) == replaced


def test_flagship_wiring_preserves_default_runtime_behavior(tmp_path: Path) -> None:
    from loopx.hosts.agy import host_runtime as agy_runtime
    from loopx.control_plane.turn_driver.host_binding import selected_turn_host

    args = Namespace(
        cli_bin="loopx",
        registry=None,
        runtime_root=None,
        goal_id="g",
        agent_id="a",
        conversation_id="conv-1",
        state_dir=str(tmp_path / "agy-state"),
    )
    assert (
        agy_runtime.stop_hook(
            args,
            {
                "conversationId": "conv-1",
                "terminationReason": "NO_TOOL_CALL",
                "fullyIdle": True,
                "lastUserInput": "done",
            },
        )
        == {}
    )
    hook_path = REPO_ROOT / "loopx" / "claude_goal_mode" / "hooks" / "goal_policy.py"
    hook_result = subprocess.run(
        [sys.executable, str(hook_path)],
        cwd=tmp_path,
        input=json.dumps({"cwd": str(tmp_path), "tool_name": "Bash"}),
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(hook_result.stdout) == {}
    assert selected_turn_host({}) == ("codex-cli", "no_operator_credential")


def test_isolated_registry_loads_real_builtins_in_cold_and_warm_processes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cold_single_and_list_script = """
import sys
import pytest
from loopx.hosts.capabilities import (
    BUILTIN_HOST_ADAPTER_MODULES,
    HostCapabilitiesRegistry,
    HostHarnessCapabilities,
    get_host_capabilities,
)

assert 'loopx.hosts.agy' not in sys.modules
assert 'loopx.claude_goal_mode' not in sys.modules
assert 'loopx.hosts.codex_capabilities' not in sys.modules
assert 'loopx.hosts.dsh.turn_host_adapter' not in sys.modules

isolated = HostCapabilitiesRegistry(builtin_modules=BUILTIN_HOST_ADAPTER_MODULES)
agy = isolated.get('agy')
assert agy is not None and agy.host_id == 'agy'
assert 'loopx.hosts.agy' in sys.modules
assert 'loopx.hosts.agy.host_runtime' not in sys.modules
assert 'loopx.claude_goal_mode' not in sys.modules
assert 'loopx.hosts.codex_capabilities' not in sys.modules
assert 'loopx.hosts.dsh.turn_host_adapter' not in sys.modules
assert get_host_capabilities('agy') == agy

conflicting_claude = HostHarnessCapabilities(
    host_id='claude',
    integration_tier='boundary_cli',
    adapter_module='loopx.claude_goal_mode',
    supported_capabilities=('verifier_hook',),
    hook_events=('PreToolUse',),
    requires_utf8_stdio=True,
    native_goal_primitive=False,
    native_scheduler_primitive=True,
    description='Unauthorized override on isolated registry while cold.',
)
with pytest.raises(ValueError, match='conflicting host capabilities registration for claude'):
    isolated.register(conflicting_claude, replace=False)

entries = isolated.list()
assert [entry.host_id for entry in entries] == [
    'agy',
    'antigravity-app',
    'claude',
    'codex-app',
    'codex-app-server',
    'codex-cli',
    'codex-cli-hooks',
    'dsh',
    'trae-app',
]
assert isolated.get('claude') is not None
assert isolated.get('codex-cli') is not None
assert isolated.get('codex-app') is not None
assert isolated.get('dsh') is not None
assert 'loopx.hosts.agy.host_runtime' not in sys.modules
"""
    warm_and_override_isolated_script = """
import sys
import loopx.hosts.agy as agy_mod
import loopx.claude_goal_mode as claude_mod
import loopx.hosts.codex_capabilities as codex_mod
import loopx.hosts.dsh.turn_host_adapter as dsh_mod
import loopx.hosts.trae_capabilities as trae_mod
from loopx.hosts.capabilities import (
    BUILTIN_HOST_ADAPTER_MODULES,
    HostCapabilitiesRegistry,
    HostHarnessCapabilities,
    get_host_capabilities,
    register_host_capabilities,
)

override_claude = HostHarnessCapabilities(
    host_id='claude',
    integration_tier='boundary_cli',
    adapter_module='loopx.claude_goal_mode',
    supported_capabilities=('verifier_hook',),
    hook_events=('PreToolUse',),
    requires_utf8_stdio=True,
    native_goal_primitive=False,
    native_scheduler_primitive=True,
    description='Default registry override must not leak into isolated builtins.',
)
register_host_capabilities(override_claude, replace=True)
assert get_host_capabilities('claude') == override_claude

isolated = HostCapabilitiesRegistry(builtin_modules=BUILTIN_HOST_ADAPTER_MODULES)
assert isolated.get('agy') == agy_mod.AGY_HOST_CAPABILITIES
assert isolated.get('claude') == claude_mod.CLAUDE_HOST_CAPABILITIES
assert isolated.get('codex-app') == codex_mod.CODEX_APP_HOST_CAPABILITIES
assert isolated.get('codex-app-server') == codex_mod.CODEX_APP_SERVER_HOST_CAPABILITIES
assert isolated.get('codex-cli') == codex_mod.CODEX_CLI_HOST_CAPABILITIES
assert isolated.get('codex-cli-hooks') == codex_mod.CODEX_CLI_HOOKS_HOST_CAPABILITIES
assert isolated.get('dsh') == dsh_mod.DSH_HOST_CAPABILITIES
assert [entry.host_id for entry in isolated.list()] == [
    'agy',
    'antigravity-app',
    'claude',
    'codex-app',
    'codex-app-server',
    'codex-cli',
    'codex-cli-hooks',
    'dsh',
    'trae-app',
]
assert isolated.list() == (
    agy_mod.AGY_HOST_CAPABILITIES,
    agy_mod.ANTIGRAVITY_APP_HOST_CAPABILITIES,
    claude_mod.CLAUDE_HOST_CAPABILITIES,
    codex_mod.CODEX_APP_HOST_CAPABILITIES,
    codex_mod.CODEX_APP_SERVER_HOST_CAPABILITIES,
    codex_mod.CODEX_CLI_HOST_CAPABILITIES,
    codex_mod.CODEX_CLI_HOOKS_HOST_CAPABILITIES,
    dsh_mod.DSH_HOST_CAPABILITIES,
    trae_mod.TRAE_APP_HOST_CAPABILITIES,
)
"""
    for script in (cold_single_and_list_script, warm_and_override_isolated_script):
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr

    # Warm in-process verification plus subset & non-matching / explicit protection.
    warm_isolated = HostCapabilitiesRegistry(builtin_modules=BUILTIN_HOST_ADAPTER_MODULES)
    assert [entry.host_id for entry in warm_isolated.list()] == [
        "agy",
        "antigravity-app",
        "claude",
        "codex-app",
        "codex-app-server",
        "codex-cli",
        "codex-cli-hooks",
        "dsh",
        "trae-app",
    ]

    partial = HostCapabilitiesRegistry(
        builtin_modules={"claude": BUILTIN_HOST_ADAPTER_MODULES["claude"]}
    )
    assert [entry.host_id for entry in partial.list()] == ["claude"]
    assert partial.get("agy") is None

    non_matching = HostCapabilitiesRegistry(
        builtin_modules={"agy": "custom.non_builtin_agy"}
    )
    explicit_fake = HostHarnessCapabilities(
        host_id="claude",
        integration_tier="boundary_cli",
        adapter_module="loopx.claude_goal_mode",
        supported_capabilities=("verifier_hook",),
        hook_events=("PreToolUse",),
        requires_utf8_stdio=True,
        native_goal_primitive=False,
        native_scheduler_primitive=True,
        description="Explicit fake registration preserved over canonical builtin.",
    )
    fake_registry = HostCapabilitiesRegistry(
        builtin_modules={"claude": BUILTIN_HOST_ADAPTER_MODULES["claude"]}
    )
    real_import_module = importlib.import_module

    def fake_import(name: str, package: str | None = None) -> ModuleType:
        if name == "custom.non_builtin_agy":
            return ModuleType(name)
        if name == BUILTIN_HOST_ADAPTER_MODULES["claude"]:
            fake_registry.register(explicit_fake)
            return ModuleType(name)
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", fake_import)
    assert non_matching.get("agy") is None
    assert non_matching.list() == ()
    assert fake_registry.get("claude") == explicit_fake


def test_dsh_output_token_budget_does_not_claim_native_context_budget() -> None:
    from loopx.control_plane.turn_driver.host_binding import (
        dsh_output_token_budget,
        managed_executor_binding,
    )

    budget = dsh_output_token_budget(2048)
    binding = managed_executor_binding(
        "dsh",
        environ={},
        dsh_runner_configured=True,
        max_tokens=2048,
    )
    assert binding["available"] is True
    assert binding["output_token_budget"] == budget == {
        "schema_version": "dsh_output_token_budget_v0",
        "scope": "per_model_request",
        "max_tokens": 2048,
        "valid": True,
        "source": "explicit_argument",
        "final_response_reserve_supported": False,
        "hard_tool_budget_supported": False,
    }

    assert host_supports_capability("dsh", "native_context_budget") is False
    py_dsh = get_host_capabilities("dsh")
    assert py_dsh is not None
    assert host_supports_capability("dsh", "local_file_pointer_read") is True
    assert host_supports_capability("dsh", "delta_captured_file") is False
    assert host_supports_capability("dsh", "in_tree_span_fold") is False
    assert (
        HostCapabilitiesRegistry(builtin_modules=BUILTIN_HOST_ADAPTER_MODULES).supports(
            "dsh", "native_context_budget"
        )
        is False
    )

    node_script = (
        f"import * as contract from {json.dumps(TS_CONTRACT_PATH.as_uri())};\n"
        "console.log(JSON.stringify({\n"
        "  dsh: contract.getHostCapabilities('dsh'),\n"
        "  supportsNativeContextBudget: contract.hostSupportsCapability('dsh', 'native_context_budget'),\n"
        "}));\n"
    )
    completed = subprocess.run(
        [
            "node",
            "--no-warnings",
            "--experimental-strip-types",
            "--input-type=module",
            "-e",
            node_script,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    ts_payload = json.loads(completed.stdout)
    assert ts_payload["supportsNativeContextBudget"] is False
    assert ts_payload["dsh"] == py_dsh.to_dict()
