"""Coordination glob coverage uses the real typed handler over an isolated transport."""

import json
import os
from pathlib import Path
import runpy
import subprocess

import pytest

from loopx.control_plane.coordination import configuration
from loopx.control_plane.effect_runtime import (
    EffectRuntimeInternalError, EffectRuntimeStartupError,
)


@pytest.fixture
def scope_transport(monkeypatch):
    calls = []

    def request(method, params):
        calls.append((method, params))
        result = subprocess.run(
            ["node", "--input-type=module", "-e", """
import {readFileSync} from 'node:fs';
import {createEffectRuntimeHandlers, dispatchEffectRuntimeMethod} from './loopx/control_plane/effect_runtime_handlers.ts';
const {method, params} = JSON.parse(readFileSync(0, 'utf8'));
const handlers = createEffectRuntimeHandlers({fingerprint: 'synthetic', requestShutdown() {}});
console.log(JSON.stringify(await dispatchEffectRuntimeMethod(handlers, method, params)));
"""],
            input=json.dumps({"method": method, "params": params}), text=True,
            capture_output=True, check=True, timeout=10,
            cwd=Path(__file__).resolve().parents[2],
            env={**os.environ, "LOOPX_USAGE_PING": "0"},
        )
        return json.loads(result.stdout)

    monkeypatch.setattr(configuration, "effect_runtime_result", request)
    return calls


@pytest.mark.parametrize(("required", "allowed", "covered"), [
    (["src/*.ts"], ["src/?.ts"], False),
    (["src/[ab].ts"], ["src/a.ts", "src/b.ts"], True),
    (["src/a.ts", "src/long.ts"], ["src/?.ts"], False),
    (["src/[A-Z].ts"], ["src/[a-z].ts"], False),
    (["src/-.ts"], ["src/[z-a!-b].ts"], False),
])
def test_coordination_checks_entire_declared_language(scope_transport, required, allowed, covered):
    checks = [{"required": item, "allowed": allowed} for item in required]
    assert all(configuration._prove_write_scope_coverage(checks)) is covered
    assert scope_transport == [("quota.write_scope_coverage", {"checks": checks})]


def test_delivery_never_requests_coverage_of_the_task(scope_transport):
    examples = Path(__file__).resolve().parents[2] / "examples" / "control_plane"
    for script in ("quota-action-scope-guard-smoke.py", "quota-projection-repair-state-machine-smoke.py"):
        assert runpy.run_path(str(examples / script))["main"]() == 0
    # Scope folding can still compare the Goal's own entries.
    assert all(check["required"] != "runners/openviking/**"
               for _, params in scope_transport for check in params["checks"])


@pytest.mark.parametrize("response", [None, {}, {"covered": []}, {"covered": [1]}, {"covered": [True, True]}])
def test_malformed_coverage_does_not_silently_fold(monkeypatch, response):
    monkeypatch.setattr(configuration, "effect_runtime_result", lambda *args: response)
    with pytest.raises(TypeError, match="invalid typed write-scope coverage result"):
        configuration._prove_write_scope_coverage([{"required": "src/*.ts", "allowed": ["src/**"]}])


@pytest.mark.parametrize("error_type", [EffectRuntimeInternalError, EffectRuntimeStartupError])
def test_active_coverage_errors_are_not_optional(monkeypatch, error_type):
    def request(*args):
        raise error_type("synthetic active failure", diagnostic_code="synthetic")

    monkeypatch.setattr(configuration, "effect_runtime_result", request)
    with pytest.raises(error_type):
        configuration._prove_write_scope_coverage([{"required": "src/*.ts", "allowed": ["src/**"]}])
