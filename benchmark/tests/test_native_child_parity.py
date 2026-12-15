"""Matched optional host-native delegation, with immutable continuing profiles."""
import asyncio
from dataclasses import replace
from pathlib import Path
import tomllib
from types import SimpleNamespace

import pytest

from benchmark.runtime.codex import Execution, codex_settings, native_child_instructions, prepare_codex_home


@pytest.mark.parametrize("value", [True, False, 0, -1, 1.5, "3"])
def test_child_limit_rejects_nonpositive_or_untyped_inputs(value):
    with pytest.raises(ValueError, match="native_child_limit"):
        Execution(native_child_limit=value)


@pytest.mark.parametrize("mode", ["plain", "native-goal", "heartbeat"])
def test_all_hosts_get_identical_explicit_capacity_and_default_stays_absent(tmp_path, mode):
    kwargs = dict(workspace=tmp_path, model="fixture", effort="xhigh", base_url="", wire_api="responses")
    legacy = codex_settings(execution=Execution(mode=mode), **kwargs)
    assert "[agents]" not in legacy
    assert legacy == codex_settings(execution=Execution(mode=mode, native_child_limit=None), **kwargs)
    configured = codex_settings(execution=Execution(mode=mode, native_child_limit=3), **kwargs)
    data = tomllib.loads(configured)
    assert data["agents"] == {"max_concurrent_threads_per_session": 3}
    assert configured.replace("[agents]\nmax_concurrent_threads_per_session = 3\n", "") == legacy


def test_same_session_and_restored_home_cannot_drift_capacity(tmp_path):
    home, skills = tmp_path / "home", tmp_path / "skills"
    skills.mkdir()
    execution = Execution(native_child_limit=3)
    args = dict(home=home, execution=execution, workspace=tmp_path, model="fixture",
                effort="xhigh", base_url="http://127.0.0.1:1/v1", api_key="fixture",
                wire_api="responses", skills=skills)
    prepare_codex_home(**args)
    session = home / "sessions" / "original.jsonl"
    session.parent.mkdir()
    session.write_text('{"original_session":true}\n')
    original = {p.relative_to(home): p.read_bytes() for p in [home / "config.toml", session]}
    prepare_codex_home(**args)
    assert {p: (home / p).read_bytes() for p in original} == original
    # These are also the checks run by the receiving worker after sealed restore.
    for limit in [None, 2, 4]:
        with pytest.raises(ValueError, match="settings changed within a trial"):
            prepare_codex_home(**(args | {"execution": replace(execution, native_child_limit=limit)}))
        assert {p: (home / p).read_bytes() for p in original} == original


@pytest.mark.parametrize("profile", ["official", "native-goal", "heartbeat-explore"])
def test_same_task_authorization_and_no_extra_persistent_agents(tmp_path, monkeypatch, profile):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from sforge.harness.config import SForgeConfig
    from benchmark.runtime.sforge import SForgeWorker
    monkeypatch.setenv("CODEX_AUTH_JSON_PATH", "/synthetic-credential")
    args = dict(config=SForgeConfig(agent_model="fixture", agent_effort="xhigh"),
                profile=profile, cwd=str(tmp_path), feedback_prompt="Original workspace policy\nOriginal task",
                workspace_instructions="Original workspace policy")
    legacy = SForgeWorker(**args)
    assert legacy.feedback_prompt == "Original workspace policy\nOriginal task"
    assert legacy.workspace_instructions == "Original workspace policy"
    enabled = SForgeWorker(**args, native_child_limit=3)
    shared = native_child_instructions(3)
    assert enabled.feedback_prompt == shared + "Original workspace policy\nOriginal task"
    assert enabled.workspace_instructions == shared + "Original workspace policy"
    assert "Only the parent submits" in shared
    assert "does not authorize registering persistent LoopX Agents" in shared
    assert "optional" in shared and "Stop" in shared
    with pytest.raises(ValueError, match="explicit task prompt"):
        SForgeWorker(**(args | {"feedback_prompt": None}), native_child_limit=3)
    # The existing workspace-policy owner also guards direct API callers;
    # native-only authorization cannot be injected into a restricted wrapper.
    with pytest.raises(ValueError, match="native task wrapper"):
        SForgeWorker(**(args | {"feedback": "blind"}), native_child_limit=3)


def test_worker_environment_propagates_only_explicit_capacity(tmp_path, monkeypatch):
    pytest.importorskip("harbor")
    from benchmark.runtime.harbor import BenchmarkCodex
    monkeypatch.setenv("LOOPX_NATIVE_CHILD_LIMIT", "99")
    for mode in ["heartbeat", "native-goal"]:
        agent = BenchmarkCodex(logs_dir=tmp_path / mode, model_name="fixture", execution_mode=mode,
                               native_child_limit=3)
        agent._task_path = "/usr/bin:/bin"
        agent._profile_env = lambda: {}
        env = agent._worker_env(cwd=str(tmp_path))
        assert env["LOOPX_NATIVE_CHILD_LIMIT"] == "3"
        agent.execution = replace(agent.execution, native_child_limit=None)
        assert agent._worker_env(cwd=str(tmp_path))["LOOPX_NATIVE_CHILD_LIMIT"] == ""


@pytest.mark.parametrize("limit", [None, 3])
def test_harbor_registry_failure_keeps_default_task_document_order(tmp_path, limit):
    pytest.importorskip("harbor")
    from benchmark.runtime.harbor import BenchmarkCodex

    agent = BenchmarkCodex(logs_dir=tmp_path, model_name="fixture", native_child_limit=limit)
    agent._phase_number = 2
    events = []

    async def execute(*, command, **kwargs):
        if command.startswith("test -e "):
            events.append("pending")
            return SimpleNamespace(return_code=1)
        if command.startswith("test -s "):
            events.append("registry")
            raise ConnectionError("registry transport unavailable")
        assert command.removeprefix("set -o pipefail; ").startswith("chmod 0644 ")
        events.append("chmod")
        return SimpleNamespace(return_code=0, stdout="", stderr="")

    async def upload(source, destination):
        name = Path(destination).name
        events.append(name)
        (tmp_path / name).write_bytes(source.read_bytes())

    transport = SimpleNamespace(exec=execute, upload_file=upload)
    with pytest.raises(ConnectionError, match="registry transport unavailable"):
        asyncio.run(agent._prepare_phase(transport, "Synthetic phase task.", cwd=str(tmp_path)))

    if limit is None:
        assert events == ["pending", "task.md", "task-phase-002.md", "chmod", "registry"]
        for name in ("task.md", "task-phase-002.md"):
            assert (tmp_path / name).read_text() == "# Current benchmark task\n\nSynthetic phase task.\n"
    else:
        assert events == ["pending", "registry"]
        assert not list(tmp_path.glob("task*.md"))


@pytest.mark.parametrize("limit,feedback", [("0", "native"), ("-1", "native"), ("3", "blind")])
def test_cli_rejects_invalid_collaboration_before_creating_a_trial(tmp_path, limit, feedback):
    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    from benchmark.edgebench.run import main
    with pytest.raises(SystemExit) as rejected:
        main(["--task", "fixture", "--tasks-dir", str(tmp_path), "--log-dir", str(tmp_path),
              "--run-id", "unadmitted", "--worker", "heartbeat-explore", "--model", "fixture",
              "--effort", "high", "--judge-url", "http://localhost:1", "--feedback", feedback,
              "--native-child-limit", limit])
    assert rejected.value.code == 2
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode", ["plain", "heartbeat", "turn"])
def test_custom_provider_disables_multi_agent_namespace_tools_and_websockets_unless_delegation_configured(
    tmp_path: Path, mode: str,
) -> None:
    validation = ("/bin/true",) if mode == "turn" else ()
    single_agent = tomllib.loads(
        codex_settings(
            execution=Execution(mode=mode, validation_command=validation, native_child_limit=None),
            workspace=tmp_path,
            model="deepseek-v4-1-flash-260910",
            effort="high",
            base_url="http://127.0.0.1:18080/v1",
            wire_api="responses",
        )
    )
    assert single_agent["features"]["multi_agent"] is False
    assert single_agent["features"]["multi_agent_v2"] is False
    assert single_agent["model_providers"]["harbor"]["supports_websockets"] is False

    delegated = tomllib.loads(
        codex_settings(
            execution=Execution(mode=mode, validation_command=validation, native_child_limit=2),
            workspace=tmp_path,
            model="fixture",
            effort="high",
            base_url="http://127.0.0.1:18080/v1",
            wire_api="responses",
        )
    )
    assert "multi_agent" not in delegated["features"]
    assert "multi_agent_v2" not in delegated["features"]
    assert delegated["agents"] == {"max_concurrent_threads_per_session": 2}
    assert delegated["model_providers"]["harbor"]["supports_websockets"] is False


@pytest.mark.parametrize("custom_route", [False, True], ids=["openai", "custom"])
def test_rendered_codex_settings_loads_in_real_codex_cli_and_rejects_chat_wire_api(
    tmp_path: Path,
    custom_route: bool,
) -> None:
    import os
    import shutil
    import subprocess

    codex_bin = shutil.which("codex")
    if codex_bin is None:
        pytest.skip("codex binary not installed on PATH")

    rendered_toml = codex_settings(
        execution=Execution(mode="plain", native_child_limit=None),
        workspace=Path("/task"),
        model="deepseek-v4-1-flash-260910" if custom_route else "gpt-5.4",
        effort="high",
        base_url="http://host.docker.internal:43123" if custom_route else "",
        wire_api="responses",
    )
    codex_home = tmp_path / "codex_home_ok"
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(rendered_toml, encoding="utf-8")
    loaded = subprocess.run(
        [codex_bin, "mcp", "list"],
        env={**os.environ, "CODEX_HOME": str(codex_home)},
        text=True,
        capture_output=True,
        check=False,
    )
    assert loaded.returncode == 0, loaded.stderr

    if custom_route:
        chat_toml = codex_settings(
            execution=Execution(mode="plain", native_child_limit=None),
            workspace=Path("/task"),
            model="deepseek-v4-1-flash-260910",
            effort="high",
            base_url="http://host.docker.internal:43123",
            wire_api="chat",
        )
        bad_home = tmp_path / "codex_home_chat"
        bad_home.mkdir()
        (bad_home / "config.toml").write_text(chat_toml, encoding="utf-8")
        rejected = subprocess.run(
            [codex_bin, "mcp", "list"],
            env={**os.environ, "CODEX_HOME": str(bad_home)},
            text=True,
            capture_output=True,
            check=False,
        )
        assert rejected.returncode != 0


@pytest.mark.parametrize("profile", ["official", "single"])
@pytest.mark.parametrize("custom_route", [False, True], ids=["openai", "custom"])
@pytest.mark.parametrize("wire_api", [None, "", "responses", "chat"])
def test_sforge_official_and_single_retain_responses_wire_api_and_load_in_codex_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    custom_route: bool,
    wire_api: str | None,
) -> None:
    import os
    import shutil
    import subprocess

    pytest.importorskip("sforge")
    pytest.importorskip("harbor")
    codex_bin = shutil.which("codex")
    from types import SimpleNamespace
    from sforge.harness.agent.codex import CodexAgent
    from sforge.harness.config import SForgeConfig
    from benchmark.runtime.sforge import CodexOffline, SForgeWorker

    auth_file = tmp_path / "auth.json"
    auth_file.write_text('{"tokens":{"access_token":"tok"}}', encoding="utf-8")
    monkeypatch.setenv("CODEX_AUTH_JSON_PATH", str(auth_file))
    if wire_api is None:
        monkeypatch.delenv("CODEX_WIRE_API", raising=False)
    else:
        monkeypatch.setenv("CODEX_WIRE_API", wire_api)

    async def _noop_install(self, environment):
        return None

    monkeypatch.setattr(CodexOffline, "install", _noop_install)
    monkeypatch.setattr(CodexAgent, "install_stop_hook", lambda *args: None)

    runtime_url = "http://host.docker.internal:43123"
    copied: dict[str, str] = {}

    def _exec_run(handle, command, **kwargs):
        out = (
            runtime_url
            if (custom_route and isinstance(command, list) and "OPENAI_BASE_URL" in command[-1])
            else ""
        )
        return SimpleNamespace(exit_code=0, output=out)

    def _copy(handle, source, target):
        copied[str(target)] = Path(source).read_text(encoding="utf-8")

    backend = SimpleNamespace(exec_run=_exec_run, copy_to_container=_copy)
    config = SForgeConfig(
        agent_model="deepseek-v4-1-flash-260910" if custom_route else "gpt-5.4",
        agent_effort="high",
        agent_api_base_url="https://provider.invalid/v1" if custom_route else None,
        agent_api_key="synthetic-key" if custom_route else None,
    )
    worker = SForgeWorker(config, profile=profile, cwd="/task")
    worker.install_stop_hook(backend, None, tmp_path, None)
    staged_raw = copied["/home/agent/.codex/config.toml"]
    staged = tomllib.loads(staged_raw)
    if custom_route:
        assert staged["model_providers"]["harbor"]["wire_api"] == "responses"
        assert staged["model_providers"]["harbor"]["supports_websockets"] is False
        assert staged["features"]["multi_agent"] is False
        assert staged["features"]["multi_agent_v2"] is False
    else:
        assert "model_providers" not in staged
        assert "/home/agent/.codex/auth.json" in copied

    if codex_bin is not None:
        staged_home = tmp_path / "staged_codex_home"
        staged_home.mkdir()
        (staged_home / "config.toml").write_text(staged_raw, encoding="utf-8")
        proc = subprocess.run(
            [codex_bin, "mcp", "list"],
            env={**os.environ, "CODEX_HOME": str(staged_home)},
            text=True,
            capture_output=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
