"""Fail-closed duplicate-modelId quota and cross-file caller typing contract tests."""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading

import pytest

from loopx.capabilities.native_chat import antigravity_adapter as provider
from loopx.capabilities.native_chat.antigravity_adapter import (
    AntigravityAdapter,
    discover_antigravity_language_server,
    offered_antigravity_model_options,
    probe_antigravity_endpoint,
    probe_cascade_idle,
    resolve_antigravity_model_placeholder,
)
from loopx.capabilities.native_chat.antigravity_contracts import (
    AntigravityCompletedResultDict,
    AntigravityEndpointDict,
    AntigravityInterruptedAnswerDict,
    AntigravityModelOptionDict,
    AntigravityRpcResponseDict,
)
from loopx.chat.agent import CodexChatAgentError

_REPO_ROOT = Path(__file__).resolve().parent.parent
_MODULE_FILES: tuple[Path, ...] = (
    _REPO_ROOT / "loopx/capabilities/native_chat/antigravity_contracts.py",
    _REPO_ROOT / "loopx/capabilities/native_chat/antigravity_discovery.py",
    _REPO_ROOT / "loopx/capabilities/native_chat/antigravity_cascade.py",
    _REPO_ROOT / "loopx/capabilities/native_chat/antigravity_observations.py",
    _REPO_ROOT / "loopx/capabilities/native_chat/antigravity_adapter.py",
    _REPO_ROOT / "tests/test_antigravity_adapter_contract.py",
)

_CALLER_ERROR_CAPS: dict[str, int] = {
    "loopx/capabilities/native_chat/antigravity_contracts.py": 0,
    "loopx/capabilities/native_chat/antigravity_discovery.py": 0,
    "loopx/capabilities/native_chat/antigravity_cascade.py": 0,
    "loopx/capabilities/native_chat/antigravity_observations.py": 0,
    "loopx/capabilities/native_chat/antigravity_adapter.py": 0,
    "tests/test_antigravity_adapter_contract.py": 0,
    "loopx/hosts/agy/host_runtime.py": 1,
    "loopx/capabilities/native_chat/model_settings.py": 2,
    "loopx/capabilities/native_chat/report_failure_proof.py": 6,
    "loopx/capabilities/native_chat/external_conversations.py": 37,
    "loopx/capabilities/native_chat/codex_adapter.py": 23,
    "loopx/capabilities/native_chat/manager_context.py": 0,
    "loopx/capabilities/native_chat/manager_input.py": 0,
    "loopx/capabilities/native_chat/steward_turn.py": 59,
    "loopx/chat/coordination.py": 1,
    "loopx/chat/endpoint_catalog.py": 0,
    "loopx/chat/session_open.py": 27,
    "loopx/chat/manager.py": 4,
    "loopx/chat/runtime.py": 27,
}

_SUMMARY_SUCCESS_RE = re.compile(r"^Success: no issues found in (\d+) source files?$")
_SUMMARY_FOUND_RE = re.compile(
    r"^Found \d+ errors? in \d+ files? \(checked (\d+) source files?\)$"
)


def _parse_mypy_contract_output(
    proc: subprocess.CompletedProcess[str], *, paths: Sequence[str]
) -> dict[str, list[str]]:
    """Require complete mypy execution and parse per-file diagnostics."""
    if proc.returncode not in (0, 1):
        raise AssertionError(
            f"mypy probe aborted with rc={proc.returncode}: "
            f"stderr={proc.stderr!r}, stdout={proc.stdout!r}"
        )
    if proc.stderr.strip():
        raise AssertionError(f"mypy probe produced non-empty stderr: {proc.stderr!r}")

    lines = [line.rstrip() for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        raise AssertionError("mypy probe returned empty stdout without summary line")

    summary = lines[-1]
    checked: int | None = None
    for pattern in (_SUMMARY_SUCCESS_RE, _SUMMARY_FOUND_RE):
        match = pattern.match(summary)
        if match is not None:
            checked = int(match.group(1))
            break
    if checked is None:
        raise AssertionError(f"mypy probe exited before summary line: {summary!r}")
    if checked != len(paths):
        raise AssertionError(
            f"mypy probe checked {checked} files, expected {len(paths)}: {summary!r}"
        )

    errors_by_file: dict[str, list[str]] = {entry: [] for entry in paths}
    for line in lines[:-1]:
        if ": error:" not in line:
            continue
        file_part = line.split(":", 1)[0]
        if file_part not in errors_by_file:
            raise AssertionError(f"unexpected diagnostic file {file_part!r}: {line!r}")
        errors_by_file[file_part].append(line)
    return errors_by_file


def _run_mypy_contract_probe(
    paths: Sequence[str], *, extra_env: Mapping[str, str] | None = None
) -> dict[str, list[str]]:
    """Run fail-closed mypy check over callers and fail on partial/aborted runs."""
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--no-incremental",
            "--follow-imports=silent",
            *paths,
        ],
        cwd=_REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return _parse_mypy_contract_output(proc, paths=paths)


def _sample_contract_consumers() -> None:
    """Type-checked consumer exercise covering all 5 typed Antigravity contracts."""
    endpoint: AntigravityEndpointDict | None = discover_antigravity_language_server()
    if endpoint is not None:
        _url: str = endpoint["url"]
        _tok: str = endpoint["csrf_token"]
        _rpc: AntigravityRpcResponseDict = provider._rpc_post(
            _url, _tok, "GetCascadeTrajectory", {"cascadeId": "c1"}, timeout=2.0
        )
        _traj_cid = (_rpc.get("trajectory") or {}).get("cascadeId")
        _steps = _rpc["steps"]
        _copied = {**_rpc["trajectory"], "steps": _steps}
        assert _copied.get("cascadeId") == _traj_cid or True
    options: list[AntigravityModelOptionDict] = offered_antigravity_model_options()
    for item in options:
        _efforts = [
            effort["reasoning_effort"]
            for effort in (item.get("supported_reasoning_efforts") or [])
        ]
        assert isinstance(_efforts, list)
    completed: AntigravityCompletedResultDict | None = AntigravityAdapter.completed_result_observation(
        cascade_id="c1",
        request_ref="f" * 24,
        message="msg",
        started_at="2026-01-01T00:00:00Z",
        completed_at="2026-01-01T00:00:05Z",
        work_dir=_REPO_ROOT,
    )
    if completed is not None:
        _msg: str = completed["response"]["message"]
        assert isinstance(_msg, str)
    interrupted: AntigravityInterruptedAnswerDict | None = (
        AntigravityAdapter.interrupted_answer_observation(
            cascade_id="c1",
            request_ref="f" * 24,
            message="msg",
            started_at="2026-01-01T00:00:00Z",
            completed_at="2026-01-01T00:00:05Z",
            input_anchor={"thread_id": "c1", "start_step_index": 0, "input_sha256": "0" * 64},
        )
    )
    if interrupted is not None:
        _first = interrupted["visible_results"][0]
        assert isinstance(_first, dict)


@pytest.mark.parametrize(
    "bad_alias",
    ["malformed-string", 123, ["MODEL_PLACEHOLDER_M417"]],
)
def test_duplicate_model_id_with_malformed_alias_fails_closed_on_quota(
    monkeypatch: pytest.MonkeyPatch,
    bad_alias: object,
) -> None:
    """Conflicting duplicate modelId rows must return None even with non-dict modelOrAlias."""
    future_reset = "2030-01-01T00:00:00Z"
    conflicting_rows: list[dict[str, object]] = [
        {
            "modelId": "gemini-4-argon-high",
            "modelOrAlias": bad_alias,
            "quotaInfo": {"remainingFraction": 0.0, "resetTime": future_reset},
        },
        {
            "modelId": "gemini-4-argon-high",
            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M417"},
            "quotaInfo": {"remainingFraction": 0.8, "resetTime": future_reset},
        },
    ]

    monkeypatch.setattr(
        provider,
        "discover_antigravity_language_server",
        lambda **_kw: {"url": "http://127.0.0.1:4321", "csrf_token": "tok"},
    )
    monkeypatch.setattr(
        provider,
        "_rpc_post",
        lambda _url, _tok, method, _payload, **_kw: (
            {
                "userStatus": {
                    "email": "synthetic@invalid.example",
                    "cascadeModelConfigData": {"clientModelConfigs": conflicting_rows},
                }
            }
            if method == "GetUserStatus"
            else {}
        ),
    )

    assert AntigravityAdapter.endpoint_model_capacity(model_id="gemini-4-argon-high") is None

    # Policy-off / unambiguous single valid row continues returning exact capacity.
    monkeypatch.setattr(
        provider,
        "_rpc_post",
        lambda _url, _tok, method, _payload, **_kw: (
            {
                "userStatus": {
                    "email": "synthetic@invalid.example",
                    "cascadeModelConfigData": {"clientModelConfigs": [conflicting_rows[1]]},
                }
            }
            if method == "GetUserStatus"
            else {}
        ),
    )
    cap = AntigravityAdapter.endpoint_model_capacity(model_id="gemini-4-argon-high")
    assert cap is not None
    assert cap["remaining_fraction"] == pytest.approx(0.8)
    assert cap["normal_completion"] is True

    # Placeholder resolution still rejects malformed non-dict modelOrAlias rows.
    with pytest.raises(CodexChatAgentError) as raised:
        resolve_antigravity_model_placeholder(
            "gemini-4-argon-high",
            dynamic_configs=[{"modelId": "gemini-4-argon-high", "modelOrAlias": bad_alias}],
        )
    assert raised.value.error_code == "unsupported_configuration"
    assert resolve_antigravity_model_placeholder(
        "gemini-4-argon-high",
        dynamic_configs=[conflicting_rows[1]],
    ) == ("gemini-4-argon-high", "MODEL_PLACEHOLDER_M417")


def test_mypy_contract_probe_rejects_early_exit_or_aborted_run(tmp_path: Path) -> None:
    sample_paths = ("a.py", "b.py")
    with pytest.raises(AssertionError, match="aborted with rc=2"):
        _parse_mypy_contract_output(
            subprocess.CompletedProcess(["mypy"], 2, stdout="", stderr=""),
            paths=sample_paths,
        )
    with pytest.raises(AssertionError, match="non-empty stderr"):
        _parse_mypy_contract_output(
            subprocess.CompletedProcess(
                ["mypy"],
                1,
                stdout="Success: no issues found in 2 source files\n",
                stderr="MYPYPATH error",
            ),
            paths=sample_paths,
        )
    with pytest.raises(AssertionError, match="before summary line"):
        _parse_mypy_contract_output(
            subprocess.CompletedProcess(
                ["mypy"],
                1,
                stdout="Found 1 error in 1 file (errors prevented further checking)\n",
                stderr="",
            ),
            paths=sample_paths,
        )
    with pytest.raises(AssertionError, match="checked 1 files, expected 2"):
        _parse_mypy_contract_output(
            subprocess.CompletedProcess(
                ["mypy"],
                0,
                stdout="Success: no issues found in 1 source file\n",
                stderr="",
            ),
            paths=sample_paths,
        )

    broken_stubs = tmp_path / "stubs"
    (broken_stubs / "loopx").mkdir(parents=True)
    (broken_stubs / "loopx" / "__init__.pyi").write_text("def broken(:\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="aborted with rc=2"):
        _run_mypy_contract_probe(
            ["loopx/capabilities/native_chat/antigravity_adapter.py"],
            extra_env={"MYPYPATH": str(broken_stubs)},
        )


def test_antigravity_adapter_preserves_caller_typing_contracts() -> None:
    paths = tuple(_CALLER_ERROR_CAPS)
    errors_by_file = _run_mypy_contract_probe(paths)
    for file_path, max_errors in _CALLER_ERROR_CAPS.items():
        observed = errors_by_file[file_path]
        assert len(observed) <= max_errors, (
            f"{file_path} exceeded caller mypy budget {max_errors} with {len(observed)}: {observed}"
        )

    for guarded_caller in (
        "loopx/hosts/agy/host_runtime.py",
        "loopx/capabilities/native_chat/model_settings.py",
        "loopx/capabilities/native_chat/report_failure_proof.py",
    ):
        err_text = "\n".join(errors_by_file[guarded_caller])
        for forbidden in (
            "antigravity_adapter",
            "_rpc_post",
            "discover_antigravity_language_server",
            "offered_antigravity_model_options",
            "_read_trajectory_steps",
            "_local_url",
            "\"object\" has no attribute \"get\"",
            "\"object\" has no attribute \"__iter__\"",
            "Incompatible types in assignment",
        ):
            assert forbidden not in err_text, (
                f"{guarded_caller} regressed on {forbidden!r}:\n{err_text}"
            )


def test_antigravity_adapter_surface_parity_zero_any_and_size() -> None:
    for file_path in _MODULE_FILES:
        src = file_path.read_text(encoding="utf-8")
        lines = src.splitlines()
        assert len(lines) < 1000, f"{file_path} exceeds 1000 LOC ({len(lines)})"
        assert not any(re.search(r"#\s*" + "type:" + r"\s*ignore", line) for line in lines), (
            f"{file_path} contains type ignore comment"
        )
        tree = ast.parse(src)
        nofollow_nodes = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr == "O_" + "NOFOLLOW"
        ]
        assert not nofollow_nodes, f"{file_path} contains bare os.O_NOFOLLOW attribute access"
        any_nodes = [
            node
            for node in ast.walk(tree)
            if (isinstance(node, ast.Name) and node.id == "Any")
            or (isinstance(node, ast.Attribute) and node.attr == "Any")
        ]
        assert not any_nodes, f"{file_path} still references typing.Any ({len(any_nodes)} nodes)"

    required_exports = (
        "AntigravityActivity",
        "AntigravityAdapter",
        "ANTIGRAVITY_DEFAULT_MODEL",
        "ANTIGRAVITY_DEFAULT_REASONING_EFFORT",
        "ANTIGRAVITY_IDLE_TIMEOUT_SEC",
        "ANTIGRAVITY_LARGE_CASCADE_POLL_THRESHOLD",
        "ANTIGRAVITY_MAX_CASCADE_STEPS",
        "ANTIGRAVITY_MODEL_OPTIONS",
        "ANTIGRAVITY_MODEL_PLACEHOLDERS",
        "ANTIGRAVITY_ROLLOVER_MAX_ITEM_CHARS",
        "ANTIGRAVITY_ROLLOVER_MAX_MESSAGES",
        "ANTIGRAVITY_ROLLOVER_MAX_TOTAL_CHARS",
        "discover_antigravity_language_server",
        "offered_antigravity_model_options",
        "probe_antigravity_endpoint",
        "probe_cascade_idle",
        "resolve_antigravity_model_placeholder",
        "_rpc_post",
        "_local_url",
        "_read_trajectory_steps",
        "_turn_progress_snapshot",
        "parse_agent_response",
        "manager_input_matches",
        "os",
        "subprocess",
        "time",
    )
    for export in required_exports:
        assert hasattr(provider, export), f"missing compatibility export: {export}"
    assert discover_antigravity_language_server is provider.discover_antigravity_language_server
    assert offered_antigravity_model_options is provider.offered_antigravity_model_options
    assert probe_antigravity_endpoint is provider.probe_antigravity_endpoint
    assert probe_cascade_idle is provider.probe_cascade_idle


def test_idle_canceled_step_with_corrupt_payload_retires_turn_without_cancel_rpc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Settled CORTEX_STEP_STATUS_CANCELED with non-dict plannerResponse/errorMessage must retire active turn cleanly."""
    sent_prompts: list[str] = []
    cancel_calls = 0

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            del format, args

        def do_POST(self) -> None:
            nonlocal cancel_calls
            content_len = int(self.headers.get("Content-Length", "0"))
            parsed = json.loads(self.rfile.read(content_len))
            assert isinstance(parsed, dict)
            method = self.path.rsplit("/", 1)[-1]
            resp: dict[str, object]
            if method == "GetCascadeModelConfigData":
                resp = {
                    "clientModelConfigs": [
                        {
                            "modelId": "gemini-4-argon-high",
                            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M417"},
                        }
                    ]
                }
            elif method == "StartCascade":
                resp = {"cascadeId": "cascade-cancel-1"}
            elif method == "GetCascadeTrajectory":
                cid = str(parsed.get("cascadeId") or "")
                resp = {
                    "trajectory": {"cascadeId": cid},
                    "numTotalSteps": 2 if sent_prompts else 0,
                    "status": "CASCADE_RUN_STATUS_IDLE",
                }
            elif method == "SendUserCascadeMessage":
                items = parsed.get("items")
                assert isinstance(items, list) and items and isinstance(items[0], dict)
                sent_prompts.append(str(items[0].get("text") or ""))
                resp = {}
            elif method == "GetCascadeTrajectorySteps":
                steps: list[dict[str, object]] = [
                    {
                        "type": "CORTEX_STEP_TYPE_USER_INPUT",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {
                            "createdAt": "2026-11-26T00:00:00Z",
                            "executionId": "exec-cancel-1",
                        },
                        "userInput": {"items": [{"text": sent_prompts[-1]}]},
                    },
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_CANCELED",
                        "metadata": {
                            "createdAt": "2026-11-26T00:00:01Z",
                            "executionId": "exec-cancel-1",
                        },
                        "plannerResponse": "corrupt-non-dict",
                        "errorMessage": "corrupt-non-dict",
                    },
                ]
                start_idx = int(parsed.get("startIndex") or 0)
                end_idx = int(parsed.get("endIndex") or len(steps))
                resp = {"steps": steps[start_idx:end_idx]}
            elif method == "CancelCascadeInvocation":
                cancel_calls += 1
                resp = {}
            else:
                raise AssertionError(f"unexpected RPC method: {method}")
            payload = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("ANTIGRAVITY_LS_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "synthetic-csrf-token")
    try:
        adapter = AntigravityAdapter.start(
            work_dir=tmp_path,
            objective="Test idle canceled terminal verification.",
        )
        with pytest.raises(CodexChatAgentError, match="cancelled step") as exc_info:
            adapter.start_turn("cancel probe")
        assert exc_info.value.error_code == "upstream_transport_failure"
        assert cancel_calls == 0
        assert adapter._active_turn_id is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("reconnect_mode", ["transport_retry", "endpoint_refresh"])
@pytest.mark.parametrize("drop_method", ["GetCascadeTrajectory", "GetCascadeTrajectorySteps"])
def test_antigravity_reconnect_grace_tolerates_transient_canceled_step_then_resumes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reconnect_mode: str,
    drop_method: str,
) -> None:
    """After an LS restart reconnect, a brief IDLE cancelled step must wait for auto-resume."""
    import loopx.capabilities.native_chat.antigravity_adapter as agy_mod
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.chat.agent import CodexChatAgentError

    sent_prompts: list[str] = []
    cancel_calls = 0
    traj_polls = 0
    injected_drop = False
    refreshed = False

    def _steps_for_poll(poll: int) -> list[dict[str, object]]:
        base: list[dict[str, object]] = [
            {
                "type": "CORTEX_STEP_TYPE_USER_INPUT",
                "status": "CORTEX_STEP_STATUS_DONE",
                "metadata": {"createdAt": "2026-12-05T10:35:00Z", "executionId": "exec-r1"},
                "userInput": {"items": [{"text": sent_prompts[-1]}]},
            },
        ]
        if poll == 1 or (poll == 2 and drop_method == "GetCascadeTrajectorySteps"):
            base.append({
                "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
                "status": "CORTEX_STEP_STATUS_RUNNING",
                "metadata": {"createdAt": "2026-12-05T10:36:00Z", "executionId": "exec-r1"},
                "runCommand": {"commandLine": "echo working"},
            })
            return base
        base.append({
            "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
            "status": "CORTEX_STEP_STATUS_CANCELED",
            "metadata": {"createdAt": "2026-12-05T10:36:00Z", "executionId": "exec-r1"},
            "runCommand": {"commandLine": "echo working"},
        })
        if poll in {2, 3}:
            return base
        base.append({
            "type": "CORTEX_STEP_TYPE_SYSTEM_MESSAGE",
            "status": "CORTEX_STEP_STATUS_DONE",
            "metadata": {
                "createdAt": "2026-12-05T10:38:31Z",
                "executionId": "exec-r1",
                "source": "CORTEX_STEP_SOURCE_SYSTEM",
            },
        })
        if poll == 4:
            base.append({
                "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                "status": "CORTEX_STEP_STATUS_GENERATING",
                "metadata": {"createdAt": "2026-12-05T10:38:32Z", "executionId": "exec-r1"},
                "plannerResponse": {"response": "Resuming after server restart..."},
            })
            return base
        base.append({
            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
            "status": "CORTEX_STEP_STATUS_DONE",
            "metadata": {"createdAt": "2026-12-05T10:38:40Z", "executionId": "exec-r1"},
            "plannerResponse": {
                "response": "Completed cleanly after server restart.",
                "stopReason": "STOP_REASON_STOP_PATTERN",
            },
        })
        return base

    def _fake_rpc(url: str, token: str, method: str, payload: dict[str, object], *, timeout: float) -> dict[str, object]:
        nonlocal cancel_calls, traj_polls, injected_drop
        if method == "GetCascadeModelConfigData":
            return {
                "clientModelConfigs": [{
                    "modelId": "gemini-4-argon-high",
                    "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M417"},
                }]
            }
        if method == "StartCascade":
            return {"cascadeId": "cascade-restart-resume"}
        if method == "SendUserCascadeMessage":
            items = payload.get("items")
            assert isinstance(items, list) and items and isinstance(items[0], dict)
            sent_prompts.append(str(items[0].get("text") or ""))
            return {}
        if method == "GetCascadeTrajectory":
            if not sent_prompts:
                return {"trajectory": {"cascadeId": "cascade-restart-resume"}, "numTotalSteps": 0, "status": "CASCADE_RUN_STATUS_IDLE"}
            if drop_method == method and traj_polls == 1 and not injected_drop:
                injected_drop = True
                raise CodexChatAgentError("connection reset", gate=None, error_code="antigravity_transport_error")
            traj_polls += 1
            steps = _steps_for_poll(traj_polls)
            running_polls = {1, 2, 4} if drop_method == "GetCascadeTrajectorySteps" else {1, 4}
            status = "CASCADE_RUN_STATUS_RUNNING" if traj_polls in running_polls else "CASCADE_RUN_STATUS_IDLE"
            return {"trajectory": {"cascadeId": "cascade-restart-resume"}, "numTotalSteps": len(steps), "status": status}
        if method == "GetCascadeTrajectorySteps":
            if drop_method == method and traj_polls == 2 and not injected_drop:
                injected_drop = True
                raise CodexChatAgentError("connection reset", gate=None, error_code="antigravity_transport_error")
            steps = _steps_for_poll(traj_polls)
            raw_start, raw_end = payload.get("startIndex"), payload.get("endIndex")
            start_idx = raw_start if isinstance(raw_start, int) else 0
            end_idx = raw_end if isinstance(raw_end, int) else len(steps)
            return {"steps": steps[start_idx:end_idx]}
        if method == "CancelCascadeInvocation":
            cancel_calls += 1
            return {}
        raise AssertionError(f"unexpected RPC method: {method}")

    monkeypatch.setattr(agy_mod, "_rpc_post", _fake_rpc)
    monkeypatch.setenv("ANTIGRAVITY_LS_URL", "http://127.0.0.1:49999")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "synthetic-csrf-token")
    adapter = AntigravityAdapter.start(
        work_dir=tmp_path,
        objective="Test server-restart cancelled-step grace window.",
    )
    monkeypatch.setattr(adapter._interrupted, "wait", lambda _sec=None: False)
    if reconnect_mode == "endpoint_refresh":
        def _refresh(*_args: object, **_kwargs: object) -> bool:
            nonlocal refreshed
            refreshed = True
            return True

        monkeypatch.setattr(adapter, "_refresh_endpoint", _refresh)
    else:
        monkeypatch.setattr(adapter, "_refresh_endpoint", lambda *_a, **_kw: False)

    result = adapter.start_turn("resume after restart")
    assert result["message"] == "Completed cleanly after server restart."
    assert len(sent_prompts) == 1
    assert cancel_calls == 0
    assert traj_polls >= 5
    if reconnect_mode == "endpoint_refresh":
        assert refreshed is True


def test_antigravity_reconnect_grace_fails_once_grace_expires_on_persistent_canceled_step(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If a post-reconnect cancelled cascade never resumes before grace expires, fail truthfully."""
    import loopx.capabilities.native_chat.antigravity_adapter as agy_mod
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.chat.agent import CodexChatAgentError

    sent_prompts: list[str] = []
    cancel_calls = 0
    traj_polls = 0
    idle_canceled_polls = 0
    injected_drop = False
    fake_now = [100.0]

    def _fake_rpc(url: str, token: str, method: str, payload: dict[str, object], *, timeout: float) -> dict[str, object]:
        nonlocal cancel_calls, traj_polls, idle_canceled_polls, injected_drop
        if method == "GetCascadeModelConfigData":
            return {
                "clientModelConfigs": [{
                    "modelId": "gemini-4-argon-high",
                    "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M417"},
                }]
            }
        if method == "StartCascade":
            return {"cascadeId": "cascade-restart-dead"}
        if method == "SendUserCascadeMessage":
            items = payload.get("items")
            assert isinstance(items, list) and items and isinstance(items[0], dict)
            sent_prompts.append(str(items[0].get("text") or ""))
            return {}
        if method == "GetCascadeTrajectory":
            if not sent_prompts:
                return {"trajectory": {"cascadeId": "cascade-restart-dead"}, "numTotalSteps": 0, "status": "CASCADE_RUN_STATUS_IDLE"}
            if traj_polls == 1 and not injected_drop:
                injected_drop = True
                raise CodexChatAgentError("connection reset", gate=None, error_code="antigravity_transport_error")
            traj_polls += 1
            if traj_polls == 1:
                return {"trajectory": {"cascadeId": "cascade-restart-dead"}, "numTotalSteps": 2, "status": "CASCADE_RUN_STATUS_RUNNING"}
            idle_canceled_polls += 1
            return {"trajectory": {"cascadeId": "cascade-restart-dead"}, "numTotalSteps": 2, "status": "CASCADE_RUN_STATUS_IDLE"}
        if method == "GetCascadeTrajectorySteps":
            step_status = "CORTEX_STEP_STATUS_RUNNING" if traj_polls == 1 else "CORTEX_STEP_STATUS_CANCELED"
            steps = [
                {
                    "type": "CORTEX_STEP_TYPE_USER_INPUT",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {"createdAt": "2026-12-05T10:35:00Z", "executionId": "exec-r2"},
                    "userInput": {"items": [{"text": sent_prompts[-1]}]},
                },
                {
                    "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
                    "status": step_status,
                    "metadata": {"createdAt": "2026-12-05T10:36:00Z", "executionId": "exec-r2"},
                    "runCommand": {"commandLine": "echo dead"},
                },
            ]
            raw_start, raw_end = payload.get("startIndex"), payload.get("endIndex")
            start_idx = raw_start if isinstance(raw_start, int) else 0
            end_idx = raw_end if isinstance(raw_end, int) else len(steps)
            return {"steps": steps[start_idx:end_idx]}
        if method == "CancelCascadeInvocation":
            cancel_calls += 1
            return {}
        raise AssertionError(f"unexpected RPC method: {method}")

    import time

    monkeypatch.setattr(agy_mod, "_rpc_post", _fake_rpc)
    monkeypatch.setattr(agy_mod, "ANTIGRAVITY_RECONNECT_CANCEL_GRACE_SEC", 2.0)
    monkeypatch.setattr(time, "monotonic", lambda: fake_now[0])
    monkeypatch.setenv("ANTIGRAVITY_LS_URL", "http://127.0.0.1:49999")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "synthetic-csrf-token")
    adapter = AntigravityAdapter.start(
        work_dir=tmp_path,
        objective="Test server-restart grace expiry on permanent cancellation.",
    )
    monkeypatch.setattr(adapter, "_refresh_endpoint", lambda *_a, **_kw: False)

    def _advance_wait(sec: float | None = None) -> bool:
        fake_now[0] += float(sec or 0.5)
        return False

    monkeypatch.setattr(adapter._interrupted, "wait", _advance_wait)
    with pytest.raises(CodexChatAgentError, match="cancelled step") as exc_info:
        adapter.start_turn("permanent cancel after restart")
    assert exc_info.value.error_code == "upstream_transport_failure"
    assert cancel_calls == 0
    assert adapter._active_turn_id is None
    assert idle_canceled_polls >= 2


def test_chat_store_reexports_preserve_caller_imports_and_mypy_contracts() -> None:
    from loopx.chat import store as chat_store
    from loopx.control_plane.collaboration import source_chat_observation

    for symbol in (
        "CHAT_SESSION_SCHEMA_VERSION",
        "CHAT_TURN_SCHEMA_VERSION",
        "_opaque_id",
        "_read_json",
    ):
        assert getattr(chat_store, symbol) is getattr(source_chat_observation, symbol)

    caller_paths = (
        "loopx/chat/session_open.py",
        "loopx/chat/runtime.py",
        "loopx/chat/ingress.py",
        "loopx/chat/event_cache.py",
        "loopx/capabilities/native_chat/external_conversations.py",
        "loopx/capabilities/native_chat/conversation_bindings.py",
        "loopx/extensions/lark/owner_attention.py",
        "loopx/extensions/lark/private_conversations.py",
        "loopx/extensions/lark/private_delivery_discovery.py",
        "loopx/extensions/lark/private_ingress.py",
        "loopx/extensions/lark/private_mention_topics.py",
        "loopx/extensions/lark/private_steward_triage.py",
        "loopx/extensions/lark/steward_reports.py",
    )
    errors_by_file = _run_mypy_contract_probe(caller_paths)
    for caller in caller_paths:
        reexport_errors = [
            err for err in errors_by_file[caller]
            if 'Module "loopx.chat.store" does not explicitly export attribute' in err
        ]
        assert reexport_errors == [], f"{caller} hit implicit re-export error: {reexport_errors}"
    assert (
        len(errors_by_file["loopx/chat/session_open.py"])
        <= _CALLER_ERROR_CAPS["loopx/chat/session_open.py"]
    )
