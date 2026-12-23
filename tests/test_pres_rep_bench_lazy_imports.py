from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.presentation.request_control_api",
        [
            "loopx.chat",
            "loopx.feedback",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.collaboration.goal_instance_scope",
            "loopx.control_plane.collaboration.request_amendment",
            "loopx.control_plane.projects.registry_codec",
            "loopx.capabilities.manager_context",
        ],
        "RequestControlMixin",
    ),
    (
        "loopx.extensions.lark.periodic_report_request",
        [
            "loopx.agent_registry",
            "loopx.control_plane.runtime.goal_project_route",
            "loopx.extensions.ts_runtime",
            "loopx.extensions.lark.event_collector",
            "loopx.extensions.lark.event_inbox",
            "loopx.extensions.lark.goal_channel_contracts",
            "loopx.extensions.lark.goal_channel_targets",
        ],
        "bind_lark_periodic_report_source",
    ),
    (
        "loopx.cli_commands.benchmark_dispatch",
        [
            "loopx.history",
            "loopx.registry",
            "loopx.control_plane.runtime.goal_project_route",
            "loopx.cli_commands.benchmark_boundary",
            "loopx.cli_commands.benchmark_concurrency",
            "loopx.cli_commands.benchmark_experiment_board",
            "loopx.cli_commands.benchmark_golden_cases",
        ],
        "handle_benchmark_command",
    ),
]


def test_pres_rep_bench_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, attr_name in CASES:
        probe = f"""
import importlib, json, sys
mod = importlib.import_module({module_name!r})
print(json.dumps({{
    "callable": callable(getattr(mod, {attr_name!r})),
    "leaked": [item for item in {forbidden!r} if item in sys.modules],
    "loopx_mods": len([item for item in sys.modules if item.startswith("loopx.")]),
}}))
"""
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        assert data["callable"] is True
        assert data["leaked"] == [], f"{module_name} eagerly loaded {data['leaked']}"
        assert data["loopx_mods"] <= 15, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_pres_rep_bench_lazy_getattr_exports_resolve() -> None:
    from loopx.cli_commands import benchmark_dispatch
    from loopx.extensions.lark import periodic_report_request
    from loopx.presentation import request_control_api

    assert callable(request_control_api.control_request)
    assert callable(periodic_report_request.acknowledge_lark_event_inbox)
    assert isinstance(benchmark_dispatch.BENCHMARK_PROJECT_COMMANDS, (set, frozenset))
    assert callable(benchmark_dispatch.register_benchmark_study_commands)
