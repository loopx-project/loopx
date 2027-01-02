"""SForge transport for the shared workers. SForge owns tasks and evaluation."""

from __future__ import annotations

import asyncio
import json
import os
import shlex
import shutil
import tarfile
import tempfile
import time
import uuid
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from sforge.harness.agent.codex import CodexAgent
from loopx.control_plane.goals.goal_vision_policy import DEFAULT_PLANNING_HORIZON_GOAL
from loopx.control_plane.work_items.stride_policy_codec import LIVE_STRIDE_STRATEGY

from benchmark.edgebench.feedback import FEEDBACK_MODES
from benchmark.edgebench.feedback_hook import FEEDBACK_PAYLOAD

from .codex import (
    DEFAULT_REPLAN_AFTER_TURNS,
    Execution,
    codex_settings,
    native_child_instructions,
    normalize_claim_ttl_seconds,
    prepare_codex_home,
    resolve_benchmark_frontier_allowlist,
)
from .codex_offline import CodexOffline, MODEL_CATALOG_REMOTE, stage_portable_python
from .codex_readiness import native_readiness_budget
from .harbor import (
    BenchmarkCodex, _CONTROL, _CODEX_HOME, _PYTHON, _SCHEDULER_STATE, _SRC,
)
from .research_probe import resolve_execution_observation
from .scheduler import worker_command


# Experiment profiles, local to the research runner; not new LoopX modes.
PROFILE_MODES = {
    "official": "plain",
    "single": "plain",
    "native-goal": "native-goal",
    "heartbeat-resume": "heartbeat",
    "heartbeat-explore": "heartbeat",
    "turn-resume": "turn",
}
PROFILES = tuple(PROFILE_MODES)
DEFAULT_TIMEOUT_SECONDS = 18 * 60 * 60
_RUNTIME_CREDENTIAL_PLACEHOLDER = "runtime-managed-credential"


def profile_execution(profile, *, task_entry=None, context_delivery=None,
                      turn_envelope=False, complete_turn=False,
                      validation_command=None, native_child_limit=None,
                      semantic_unit_fold_json=None,
                      context_strategy_mode=None):
    """Resolve the native experiment arm through the shared runtime contract."""
    if profile not in PROFILE_MODES:
        raise ValueError("Unknown benchmark worker profile")
    return Execution(
        mode=PROFILE_MODES[profile], task_entry=task_entry, context_delivery=context_delivery,
        turn_envelope=turn_envelope, complete_turn=complete_turn, native_child_limit=native_child_limit,
        validation_command=() if validation_command is None else validation_command,
        semantic_unit_fold_json=semantic_unit_fold_json,
        context_strategy_mode="off" if context_strategy_mode is None else context_strategy_mode,
    )


class SForgeEnvironment:
    """Adapt the existing install/bootstrap calls to a native SForge handle."""

    default_user = "agent"

    def __init__(self, backend, handle, *, setup_proxy=None):
        self.backend, self.handle = backend, handle
        self.setup_env = ({key: setup_proxy for key in
                           ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")}
                          if setup_proxy else {})

    async def exec(self, command, *, user=None, env=None, cwd=None, timeout_sec=None):
        result = self.backend.exec_run_with_exit_code(
            self.handle, ["/bin/bash", "-c", command], timeout=timeout_sec or 300,
            user=user or self.default_user, workdir=cwd,
            environment={**self.setup_env, **(env or {})},
        )
        if result.timed_out:
            raise TimeoutError("SForge transport command exceeded its deadline")
        return SimpleNamespace(stdout=result.output, stderr="", return_code=result.exit_code)

    async def upload_file(self, source, target):
        self.backend.copy_to_container(self.handle, Path(source), PurePosixPath(target))

    async def upload_dir(self, source, target):
        remote = f"/tmp/benchmark-upload-{uuid.uuid4().hex}.tar"
        with tempfile.TemporaryDirectory(prefix="benchmark-upload-") as directory:
            archive = Path(directory) / "payload.tar"
            with tarfile.open(archive, "w") as bundle:
                bundle.add(source, arcname=".")
            await self.upload_file(archive, remote)
            result = await self.exec(
                f"mkdir -p {shlex.quote(target)} && tar -xf {remote} -C "
                f"{shlex.quote(target)} && rm {remote}", user="root",
            )
            if result.return_code:
                raise RuntimeError("SForge directory upload failed")


_CARGO_TARGET_DIR = "/tmp/sforge-cargo-target"


class _SForgeBenchmarkCodex(BenchmarkCodex):
    """Stage the SForge shell default in the shared installer's single profile write."""

    def _shell_path_restore(self) -> str:
        return super()._shell_path_restore() + f'\nexport CARGO_TARGET_DIR="${{CARGO_TARGET_DIR:-{_CARGO_TARGET_DIR}}}"'


class SForgeWorker(CodexAgent):
    """Native SForge lifecycle with an explicitly selected worker profile.

    The native hook callback is the installation seam. Only the official
    profile installs the native Stop hook; the other workers own completion.
    """

    name = "loopx-benchmark-worker"
    install_cmds = []  # Offline payload is installed through the native hook seam.
    default_api_base_url = "https://chatgpt.com"

    def __init__(self, config, *, profile: str, cwd: str,
                 timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
                 feedback_prompt: str | None = None,
                 feedback: str = "native",
                 workspace_instructions: str | None = None,
                 task_objective: str | None = None,
                 task_entry: str | None = None,
                 validation_command: list[str] | tuple[str, ...] | None = None,
                 turn_envelope: bool = False,
                 context_delivery: str | None = None,
                 execution_observation: str | None = None,
                 native_child_limit: int | None = None,
                 provider_request_admission: bool = False,
                 native_goal_continue: bool = False,
                 native_readiness_total_seconds: float | None = None,
                 native_readiness_attempt_seconds: float | None = None,
                 replan_after_turns: int | None = None,
                 replan_after_todos: int | None = None,
                 planning_horizon_goal: bool | None = None,
                 checkpoint_request_path: str | None = None,
                 checkpoint_request: bytes | None = None,
                 warm_start=None, research_sidecar: bool = False,
                 native_result_scope: dict | None = None, complete_turn: bool = False,
                 claim_ttl_seconds: int | None = None,
                 semantic_unit_fold_json: str | None = None,
                 context_strategy_mode: str | None = None,
                 workload_class: str | None = None,
                 allow_frontier_models: Sequence[str] = ()):
        super().__init__(config)
        self.claim_ttl_seconds = normalize_claim_ttl_seconds(claim_ttl_seconds)
        self.workload_class = (
            workload_class.strip()
            if isinstance(workload_class, str) and workload_class.strip()
            else None
        )
        self.allow_frontier_models = resolve_benchmark_frontier_allowlist(
            allow_frontier_models,
            env={},
        )
        self.execution = profile_execution(
            profile, task_entry=task_entry,
            context_delivery=context_delivery, turn_envelope=turn_envelope,
            complete_turn=complete_turn, validation_command=validation_command,
            native_child_limit=native_child_limit,
            semantic_unit_fold_json=semantic_unit_fold_json,
            context_strategy_mode=context_strategy_mode,
        )
        self.context_delivery = self.execution.context_delivery
        self.task_entry = self.execution.task_entry
        self.native_child_limit = self.execution.native_child_limit
        self.native_readiness_budget = native_readiness_budget(
            native_readiness_total_seconds, native_readiness_attempt_seconds)
        if self.native_readiness_budget is not None and (
            profile in {"official", "single"} or config.agent_api_base_url or warm_start is not None
        ):
            raise ValueError("Native readiness budget requires a fresh native Goal or heartbeat worker")
        if self.native_child_limit is not None and (not feedback_prompt or not workspace_instructions):
            raise ValueError("Native child authorization requires the explicit task prompt and workspace instructions")
        self.execution_observation = resolve_execution_observation(execution_observation)
        if self.execution_observation is not None and not profile.startswith("heartbeat-"):
            raise ValueError("execution_observation requires a heartbeat worker")
        if native_result_scope is not None and (
                profile != "heartbeat-explore" or feedback != "native"):
            raise ValueError("Native result comparison requires native Explore")
        self.native_result_scope = native_result_scope
        if type(provider_request_admission) is not bool:
            raise ValueError("provider_request_admission must be a boolean opt-in")
        if provider_request_admission and not profile.startswith("heartbeat-"):
            raise ValueError("provider_request_admission requires a heartbeat profile")
        if provider_request_admission:
            if not (config.agent_api_base_url or "").strip() or not (config.agent_api_key or "").strip():
                raise ValueError("provider_request_admission requires a custom provider URL and API key")
            if (os.environ.get("CODEX_WIRE_API") or "responses") != "responses":
                raise ValueError("provider_request_admission requires the Responses wire API")
        self.provider_request_admission = provider_request_admission
        if timeout_seconds <= 0:
            raise ValueError("Worker budget must be positive")
        if not config.agent_model or not config.agent_effort:
            raise ValueError("Explicit model and reasoning effort are required")
        if config.agent_api_base_url and not config.agent_api_key:
            raise ValueError("Custom model provider requires an API credential")
        if not config.agent_api_base_url and not os.environ.get("CODEX_AUTH_JSON_PATH"):
            raise ValueError("Set CODEX_AUTH_JSON_PATH to the trial credential source")
        if replan_after_turns is not None and replan_after_todos is not None:
            raise ValueError("Choose replan_after_turns or replan_after_todos, not both")
        if replan_after_todos is not None:
            if type(replan_after_todos) is not int or not 1 <= replan_after_todos <= 5:
                raise ValueError("replan_after_todos must be an integer between 1 and 5")
            if not self.execution.uses_loopx:
                raise ValueError("replan_after_todos requires a heartbeat profile or turn-resume")
        if replan_after_turns is not None:
            if (type(replan_after_turns) is not int or
                    not 1 <= replan_after_turns <= 6):
                raise ValueError("replan_after_turns must be an integer between 1 and 6")
            if not self.execution.uses_loopx:
                raise ValueError("replan_after_turns requires a heartbeat profile or turn-resume")
        if (replan_after_turns is None and replan_after_todos is None
                and self.execution.uses_loopx):
            replan_after_turns = DEFAULT_REPLAN_AFTER_TURNS
        self.replan_after_turns = replan_after_turns
        self.replan_after_todos = replan_after_todos
        if planning_horizon_goal is not None:
            if not isinstance(planning_horizon_goal, bool):
                raise ValueError("planning_horizon_goal must be a boolean")
            if not self.execution.uses_loopx:
                raise ValueError("planning_horizon_goal requires a heartbeat profile or turn-resume")
        self.planning_horizon_goal = (
            DEFAULT_PLANNING_HORIZON_GOAL if planning_horizon_goal is None and self.execution.uses_loopx
            else planning_horizon_goal
        )
        # Recorded, not selected: LoopX always runs the live stride policy and
        # the same value reaches worker-profile.json and runtime-receipt.json.
        self.stride_strategy = LIVE_STRIDE_STRATEGY if self.execution.uses_loopx else None
        self.checkpoint_request_path = None
        self.checkpoint_request = checkpoint_request
        if checkpoint_request is not None:
            if checkpoint_request_path is not None or not profile.startswith("heartbeat-"):
                raise ValueError("checkpoint_request requires a heartbeat profile and no guest-path override")
            from .checkpoint import parse_checkpoint_request
            parse_checkpoint_request(checkpoint_request)
            checkpoint_request_path = f"{_CONTROL}/checkpoint-request.json"
        if checkpoint_request_path is not None:
            if not profile.startswith("heartbeat-"):
                raise ValueError("checkpoint_request_path requires a heartbeat profile")
            from .checkpoint import normalize_checkpoint_request_path
            self.checkpoint_request_path = normalize_checkpoint_request_path(checkpoint_request_path)
        if type(research_sidecar) is not bool:
            raise ValueError("research_sidecar requires an explicit boolean")
        self.research_sidecar = research_sidecar
        self.warm_start = warm_start
        if warm_start is not None:
            if research_sidecar and not warm_start.research_sidecar:
                raise ValueError("Managed research storage requires matching warm receiver selection")
            if not profile.startswith("heartbeat-") or feedback != "native" or self.task_entry != "loopx-planned":
                raise ValueError("Warm checkpoint continuation requires a planned native heartbeat worker")
            if getattr(warm_start, "native_child_limit", None) != self.native_child_limit:
                raise ValueError("Worker native child limit differs from the warm start request")
            if (getattr(warm_start, "stride_from_turns", None) is not None
                    and warm_start.normal_cadence != self.replan_after_turns):
                raise ValueError("Declared warm stride differs from worker cadence")
            warm_start.verify(cwd)
        self.profile, self.cwd = profile, cwd
        if feedback not in FEEDBACK_MODES:
            raise ValueError("Unknown feedback mode")
        if feedback != "native" and feedback_prompt is None:
            raise ValueError("Restricted feedback requires its task wrapper")
        if not isinstance(native_goal_continue, bool):
            raise ValueError("native_goal_continue must be a boolean opt-in")
        if native_goal_continue and profile != "native-goal":
            raise ValueError("native_goal_continue requires the native-goal profile")
        self.native_goal_continue = native_goal_continue
        if workspace_instructions is not None and (
            feedback != "native" or not workspace_instructions.strip()
            or feedback_prompt is None or not feedback_prompt.startswith(workspace_instructions)
        ):
            raise ValueError("Workspace feedback instructions must match the native task wrapper")
        if task_objective is not None and (
            not isinstance(task_objective, str) or not task_objective.strip()
            or workspace_instructions is None or feedback_prompt is None
            or task_objective not in feedback_prompt
        ):
            raise ValueError("Task objective must occur in the native task prompt")
        if self.native_child_limit is not None:
            assert feedback_prompt is not None and workspace_instructions is not None
            authorization = native_child_instructions(self.native_child_limit)
            feedback_prompt = authorization + feedback_prompt
            workspace_instructions = authorization + workspace_instructions
        self.feedback = feedback
        self.feedback_prompt = feedback_prompt
        self.workspace_instructions = workspace_instructions
        self.task_objective = task_objective
        self.instructions_installed = False
        self.prompt_installed = False
        self.timeout_seconds = timeout_seconds
        # The phase owns the total budget. No separate per-wake cap is needed;
        # the scheduler's transport watchdog may outlive bounded child cleanup.
        self.turn_timeout = timeout_seconds
        self.runtime = None
        self.prepared = False
        # Only the official profile delegates continuation to SForge. Heartbeat
        # workers already run a scheduler: restarting it after terminal/quiescent
        # exit duplicates that owner and can exhaust the native resume limit.
        self.resume_cmd = CodexAgent.resume_cmd if profile == "official" else None
        # SForge signs this declaration into the runtime protocol.  The setup
        # callback below is shared by every profile, but only the official
        # profile installs the Codex stop hook inside that callback.
        self.stop_hook = CodexAgent.stop_hook if profile == "official" else None

    def install_stop_hook(self, backend, handle, log_dir, logger):
        self.environment = SForgeEnvironment(
            backend, handle, setup_proxy=os.environ.get("LOOPX_INSTALL_HTTPS_PROXY"),
        )
        try:
            self._install_worker(backend, handle, log_dir, logger)
        finally:
            # Setup may build pinned frontend assets before native isolation.
            # Solver execution must never inherit this setup-only proxy.
            self.environment.setup_env = {}

    def _install_research_directory(self, backend, handle, *, restored: bool):
        from .research_artifacts import RESEARCH_DIRECTORY
        directory = shlex.quote(RESEARCH_DIRECTORY)
        # Fresh images cannot contribute unrelated data at this reserved path.
        # Warm restore has already verified bytes and modes; do not chmod them.
        prepare = (f"test -d {directory} && test ! -L {directory}" if restored else
                   f"mkdir -m 0700 {directory}")
        result = backend.exec_run(handle, ["/bin/sh", "-c",
            f'test "$(readlink -f /tmp)" = /tmp && '
            f'workspace=$(readlink -f -- {shlex.quote(self.cwd)}) && test -n "$workspace" && '
            f'case {directory}/ in "$workspace/"*) exit 1;; esac && '
            f'case "$workspace/" in {directory}/*) exit 1;; esac && '
            f'{prepare} && chown agent:agent {directory}'], user="root")
        if result.exit_code:
            raise RuntimeError("Research directory is unavailable or conflicts with existing task data")

    def _install_native_result_scope(self, backend, handle):
        from .sforge_native_result import NativeResultScope, _SCOPE_FILE

        assert self.native_result_scope is not None and self.runtime is not None
        spec = dict(self.native_result_scope)
        judge_url = spec.pop("judge_url")
        # This exec runs before the solver and inherits the route supplied
        # by the run-scoped native registration, not a task's shell override.
        observed = backend.exec_run(handle, ["/bin/sh", "-c", 'printf "%s" "${SFORGE_FEEDBACK_URL:-}"'],
                                    user="root")
        if observed.exit_code:
            raise RuntimeError("Could not read the native run's feedback route")
        # Fetch once through the worker's actual route, before its solver starts.
        # The protected Python/source paths exclude task imports and shell env.
        context = backend.exec_run(handle, [f"{_PYTHON}/bin/python3", "-I", "-c",
            f"import json,runpy,sys; sys.path.insert(0, {_SRC!r}); "
            "from loopx.capabilities.explore.candidate_content import candidate_manifest_sha256; "
            "from loopx.capabilities.explore.result_writeback import record_work_finding; "
            "module=runpy.run_path(sys.argv[1]); "
            "print(json.dumps(module['read_run_evaluation_context'](sys.argv[2])))",
            f"{_SRC}/benchmark/runtime/sforge_native_result.py", observed.output], user="root")
        if context.exit_code:
            raise RuntimeError("Native result product APIs or evaluator conditions are unavailable; disable "
                               "--native-result-comparison for ordinary native feedback")
        scope = NativeResultScope(relay=observed.output, goal=self.runtime.goal_id,
                                  agent=self.runtime.agent_id, evaluation_context=json.loads(context.output), **spec)
        data = scope.install_bytes(judge_url)
        target = shlex.quote(str(_SCOPE_FILE))
        parent = shlex.quote(str(_SCOPE_FILE.parent))
        prepare = backend.exec_run(handle, ["/bin/sh", "-c",
            f"test ! -L {parent} && mkdir -p {parent} && chown root:root {parent} && "
            f"chmod 0755 {parent} && test ! -e {target} && test ! -L {target}"], user="root")
        if prepare.exit_code:
            raise RuntimeError("Native result scope cannot be staged safely")
        with tempfile.TemporaryDirectory(prefix="native-feedback-scope-") as directory:
            source = Path(directory) / "scope.json"
            source.write_bytes(data)
            backend.copy_to_container(handle, source, PurePosixPath(str(_SCOPE_FILE)))
        protected = backend.exec_run(handle, ["/bin/sh", "-c",
            f"test ! -L {target} && chown root:root {target} && chmod 0644 {target}"], user="root")
        if protected.exit_code:
            raise RuntimeError("Native result scope could not be protected")

    def _install_worker(self, backend, handle, log_dir, logger):
        self.backend, self.handle = backend, handle
        self.log_dir = log_dir
        research_paths = []
        effort = self._config.agent_effort
        common = dict(logs_dir=log_dir / "worker", model_name=self._config.agent_model,
                      reasoning_effort=effort)
        runtime_base_url = self._config.agent_api_base_url
        runtime_api_key = self._config.agent_api_key
        if self._config.agent_api_base_url:
            route = backend.exec_run(
                handle,
                ["/bin/bash", "-c", 'printf "%s" "${OPENAI_BASE_URL:-}"'],
                user="agent",
            )
            runtime_base_url = (getattr(route, "output", "") or "").strip()
            if route.exit_code or not runtime_base_url:
                raise RuntimeError("Could not read the effective model route from the trial")
            if runtime_base_url != self._config.agent_api_base_url:
                # SForge may replace a provider route with a host credential
                # gateway after constructing this Agent. Keep the provider
                # credential on the host and give child runtimes a non-secret
                # value; SForge supplies the same effective route to the outer
                # solver process.
                runtime_api_key = _RUNTIME_CREDENTIAL_PLACEHOLDER
            common["extra_env"] = {
                "OPENAI_BASE_URL": runtime_base_url,
                "OPENAI_API_KEY": runtime_api_key,
                "CODEX_AUTH_JSON_PATH": "",
            }
        if self.profile in {"official", "single"}:
            offline = CodexOffline(**common)
            asyncio.run(offline.install(self.environment))
            result = backend.exec_run(handle, "mkdir -p /home/agent/.codex", user="agent")
            if result.exit_code:
                raise RuntimeError("Could not create isolated Codex home")
            with tempfile.TemporaryDirectory(prefix="benchmark-auth-") as directory:
                home = Path(directory)
                if not self._config.agent_api_base_url:
                    shutil.copyfile(os.environ["CODEX_AUTH_JSON_PATH"], home / "auth.json")
                    (home / "auth.json").chmod(0o600)
                prepare_codex_home(
                    home, execution=Execution(mode="plain", native_child_limit=self.native_child_limit), workspace=Path(self.cwd),
                    model=self._config.agent_model, effort=effort,
                    base_url=runtime_base_url or "",
                    api_key=runtime_api_key or "", wire_api="responses", skills=None,
                    model_catalog=offline._model_catalog_source,
                    model_catalog_destination=(Path(MODEL_CATALOG_REMOTE)
                                               if offline._model_catalog_staged else None),
                    workload_class=self.workload_class,
                    explicit_frontier_allowlist=self.allow_frontier_models,
                )
                for name in ("auth.json", "config.toml"):
                    if not (home / name).exists():
                        continue
                    backend.copy_to_container(handle, home / name,
                                              PurePosixPath(f"/home/agent/.codex/{name}"))
            result = backend.exec_run(handle, ["/bin/bash", "-c",
                "chown -R agent:agent /home/agent/.codex && "
                "{ test ! -f /home/agent/.codex/auth.json || chmod 0600 /home/agent/.codex/auth.json; }"],
                user="root")
            if result.exit_code:
                raise RuntimeError("Could not protect trial credentials")
            if self.profile == "official":
                super().install_stop_hook(backend, handle, log_dir, logger)
        else:
            self.runtime = _SForgeBenchmarkCodex(
                **common, execution_mode=self.execution.mode,
                iteration_context=self.execution.context,
                validation_command=self.execution.validation_command,
                turn_timeout_sec=None,
                scheduler_timeout_sec=self.timeout_seconds,
                task_entry=self.task_entry,
                context_delivery=self.context_delivery,
                **({"execution_observation": self.execution_observation}
                   if self.execution_observation is not None else {}),
                native_child_limit=self.native_child_limit,
                **({"provider_request_admission": True} if self.provider_request_admission else {}),
                native_goal_continue=self.native_goal_continue,
                replan_after_turns=self.replan_after_turns,
                replan_after_todos=self.replan_after_todos,
                planning_horizon_goal=self.planning_horizon_goal,
                checkpoint_request_path=self.checkpoint_request_path,
                checkpoint_request=self.checkpoint_request,
                task_objective=self.task_objective,
                **({"goal_id": self.warm_start.goal_id, "agent_id": self.warm_start.agent_id,
                    "defer_codex_home": True} if self.warm_start is not None else {}),
                **({"claim_ttl_seconds": self.claim_ttl_seconds}
                   if self.claim_ttl_seconds is not None else {}),
                **({"semantic_unit_fold_json": self.execution.semantic_unit_fold_json}
                   if self.execution.semantic_unit_fold_json is not None else {}),
                context_strategy_mode=self.execution.context_strategy_mode,
                workload_class=self.workload_class,
                allow_frontier_models=self.allow_frontier_models,
            )
            asyncio.run(self.runtime.install(self.environment))
            if self.feedback == "native" and (self.execution_observation is not None
                                              or self.native_result_scope is not None):
                asyncio.run(self.runtime._install_research_entrypoint(
                    self.environment, "loopx-bind-native-candidate", "sforge_candidate_binding.py",
                    "--generated-file", "Native candidate verification is unavailable to the benchmark worker",
                ))
            if self.native_result_scope is not None:
                self._install_native_result_scope(backend, handle)
            if self.warm_start is not None:
                route_settings = {}
                if runtime_base_url:
                    worker_env = self.runtime._worker_env(cwd=self.cwd)
                    route_settings = {
                        "provider_base_url": runtime_base_url,
                        "effective_config": codex_settings(
                            execution=self.runtime.execution, workspace=Path(self.cwd),
                            model=worker_env["MODEL_NAME"], effort=worker_env["REASONING_EFFORT"],
                            base_url=runtime_base_url,
                            wire_api=worker_env["CODEX_WIRE_API"],
                            web_search=worker_env["LOOPX_WEB_SEARCH"],
                            model_catalog=self.runtime._model_catalog_source,
                            model_catalog_destination=(Path(MODEL_CATALOG_REMOTE)
                                if self.runtime._model_catalog_staged else None),
                            claim_ttl_seconds=self.claim_ttl_seconds,
                            workload_class=self.workload_class,
                            explicit_frontier_allowlist=self.allow_frontier_models,
                            env=worker_env,
                        ).encode("utf-8"),
                    }
                research_paths = asyncio.run(self.warm_start.stage(
                    self.environment, self.cwd, **route_settings))
                self._warm_command("workspace", user="root")
                result = backend.exec_run(handle,
                    ["chown", "-R", "-P", "agent:agent", self.cwd, *research_paths], user="root")
                if result.exit_code:
                    raise RuntimeError("Restored research state is not writable by its receiver"
                        if research_paths else "Restored workspace is not writable by its receiver")
            if self.checkpoint_request is not None:
                with tempfile.TemporaryDirectory(prefix="benchmark-checkpoint-") as directory:
                    declaration = Path(directory) / "request.json"
                    declaration.write_bytes(self.checkpoint_request)
                    asyncio.run(self.environment.upload_file(declaration, self.checkpoint_request_path))
                result = backend.exec_run(handle, ["/bin/bash", "-c",
                    f"chown agent:agent {shlex.quote(self.checkpoint_request_path)} && "
                    f"chmod 0600 {shlex.quote(self.checkpoint_request_path)}"], user="root")
                if result.exit_code:
                    raise RuntimeError("Could not protect the explicit checkpoint declaration")
        if self.research_sidecar:
            from .research_artifacts import RESEARCH_DIRECTORY
            self._install_research_directory(backend, handle, restored=RESEARCH_DIRECTORY in research_paths)
        # Prompt replacement describes the policy; the feedback mode owns access.
        if self.feedback != "native":
            result = backend.exec_run(handle, ["rm", "-f", "/usr/local/bin/sforge-submit"], user="root")
            if result.exit_code:
                raise RuntimeError("Could not remove unavailable submission entrypoint")
        if self.feedback == "best-only":
            from benchmark.edgebench import feedback_hook
            from benchmark.edgebench.feedback import prepare_feedback_root
            # Plain workers stage only Codex; their task image need not ship Python.
            # Heartbeat/native-goal workers already staged this same interpreter.
            if self.runtime is None:
                result = backend.exec_run(handle, ["mkdir", "-p", _PYTHON], user="root")
                if result.exit_code:
                    raise RuntimeError("Could not create best-only interpreter directory")
                asyncio.run(stage_portable_python(self.environment, _PYTHON))
                result = backend.exec_run(handle, ["chmod", "-R", "a+rX", _PYTHON], user="root")
                if result.exit_code:
                    raise RuntimeError("Best-only interpreter is unreadable by worker")
            hook_python = f"{_PYTHON}/bin/python3"
            hook = PurePosixPath("/opt/edgebench-feedback/hook.py")
            prepare_feedback_root(backend, handle)
            backend.copy_to_container(handle, Path(feedback_hook.__file__), hook)
            result = backend.exec_run(handle, [hook_python, str(hook), "--install"], user="root")
            if result.exit_code:
                raise RuntimeError("Could not install best-only Codex delivery hooks")
            result = backend.exec_run(handle, [hook_python, "-c",
                "from pathlib import Path; "
                f"Path({str(hook)!r}).read_bytes(); Path('/etc/codex/hooks.json').read_bytes()"], user="agent")
            if result.exit_code:
                raise RuntimeError("Best-only Codex delivery hooks are unreadable by worker")
        (log_dir / "worker-profile.json").write_text(json.dumps({
            "profile": self.profile, "model": self._config.agent_model,
            **self.execution.validation_receipt(),
            **self.execution.semantic_unit_fold_receipt(),
            **self.execution.context_strategy_receipt(),
            "task_entry": self.task_entry,
            "reasoning_effort": effort, "timeout_seconds": self.timeout_seconds,
            "loopx_usage_ping_enabled": False,
            **({"research_directory": RESEARCH_DIRECTORY} if self.research_sidecar else {}),
            **({"checkpoint_capture_enabled": True}
               if self.checkpoint_request_path is not None else {}),
            **({"planning_timeout_seconds": None}
               if self.task_entry == "loopx-planned" else {}),
            "stop_hook": self.profile == "official",
            **({"native_child_limit": self.native_child_limit}
               if self.native_child_limit is not None else {}),
            **(self.runtime._host_context_receipt() if self.runtime is not None else {}),
            **({"provider_request_admission": "on"} if self.provider_request_admission else {}),
            **({"native_goal_continue": True} if self.native_goal_continue else {}),
            **({"native_readiness_budget": dict(zip(("total_seconds", "attempt_seconds"),
                                                    self.native_readiness_budget))}
               if self.native_readiness_budget is not None else {}),
            "outer_resume": self.resume_cmd is not None,
            "explore_graph": self.profile == "heartbeat-explore",
            "explore_harness": self.profile == "heartbeat-explore",
            "feedback": self.feedback,
            **({"native_result_comparison": True} if self.native_result_scope is not None else {}),
            **({"execution_observation": self.execution_observation}
               if self.execution_observation is not None else {}),
            **({"feedback_delivery": "codex_hooks", "feedback_payload": FEEDBACK_PAYLOAD}
               if self.feedback == "best-only" else {}),
            **(self.runtime._replan_receipt() if self.runtime and
               self.execution.uses_loopx else {}),
        }, indent=2))

    def format_run_cmd(self, prompt_path, *, model=None, cwd="", internet=True, resume=False):
        if self.workspace_instructions is not None and not self.instructions_installed:
            if self.warm_start is None:
                self._install_workspace_instructions()
            elif self.research_sidecar:
                self._install_restored_research_instructions()
        if self.feedback_prompt is not None and not self.prompt_installed:
            with tempfile.TemporaryDirectory(prefix="benchmark-prompt-") as directory:
                prompt = Path(directory) / "task.md"
                prompt.write_text(self.feedback_prompt)
                # The native copy preserves the host mode and lands root-owned.
                # The container's agent user must read the prompt whatever
                # umask the launcher runs under.
                prompt.chmod(0o644)
                asyncio.run(self.environment.upload_file(prompt, prompt_path))
            # Native run_agent saved the pre-override wrapper. Keep its visible
            # prompt artifact aligned with what all five workers actually read.
            (self.log_dir / "agent_prompt.md").write_text(self.feedback_prompt)
            self.prompt_installed = True
        if self.profile in {"official", "single"}:
            command = super().format_run_cmd(prompt_path, model=model, cwd=cwd,
                                            internet=internet, resume=resume)
            # Native SForge predates clients/providers with a distinct max
            # effort. Undo its legacy alias instead of silently downgrading
            # the explicit trial input; all other native command behavior stays.
            if self._config.agent_effort == "max":
                command = command.replace('model_reasoning_effort="xhigh"',
                                          'model_reasoning_effort="max"', 1)
            return self._execution_command(command)
        if self.runtime is None:
            raise RuntimeError("Run the native SForge installation hook before execution")
        if not self.prepared:
            result = asyncio.run(self.environment.exec(f"cat {shlex.quote(prompt_path)}"))
            if result.return_code:
                raise RuntimeError("Native task prompt is unavailable")
            self.runtime._phase_number = 1
            if self.runtime.execution.uses_loopx:
                if self.warm_start is not None:
                    source_turns = getattr(self.warm_start, "stride_from_turns", None)
                    # Check child authority and planning horizon before changing the receiver.
                    if source_turns is not None:
                        asyncio.run(self.runtime._verify_phase_configuration(
                            self.environment, cwd=self.cwd, source_turns=source_turns))
                    elif self.native_child_limit is not None:
                        asyncio.run(self.runtime._verify_phase_configuration(self.environment, cwd=self.cwd))
                    asyncio.run(self.runtime._write_task_document(self.environment, result.stdout))
                    if self.native_child_limit is None and source_turns is None:
                        asyncio.run(self.runtime._verify_phase_configuration(self.environment, cwd=self.cwd))
                else:
                    asyncio.run(self.runtime._prepare_phase(self.environment, result.stdout, cwd=self.cwd))
                if self.profile == "heartbeat-explore" and self.warm_start is None:
                    observed = asyncio.run(self.runtime._loopx(self.environment, [
                        "configure-goal", "--goal-id", self.runtime.goal_id,
                        "--explore-graph-enabled", "--explore-harness-enabled",
                        "--explore-harness-profile", "adaptive-resilient", "--execute",
                    ], cwd=self.cwd))
                    (self.log_dir / "explore-activation.json").write_text(json.dumps(observed))
            else:
                asyncio.run(self.runtime._write_task_document(self.environment, result.stdout))
            if self.warm_start is not None:
                value = self._warm_command("context")
                source_turns = getattr(self.warm_start, "stride_from_turns", None)
                if source_turns is not None:
                    stride = value.get("stride") or {}
                    if (stride.get("from_turns") != source_turns or stride.get("to_turns") != self.replan_after_turns
                            or stride.get("checkpoint_sha256") != self.warm_start.sha256
                            or not stride.get("session_id") or stride["session_id"] != value["session"]["session_id"]):
                        raise RuntimeError("Checkpoint stride receipt differs from the requested comparison")
                    asyncio.run(self.runtime._verify_phase_configuration(self.environment, cwd=self.cwd))
            if self.warm_start is not None and not self._config.agent_api_base_url:
                auth = Path(os.environ["CODEX_AUTH_JSON_PATH"]).resolve()
                asyncio.run(self.environment.upload_file(auth, f"{_CODEX_HOME}/auth.json"))
                protected = self.backend.exec_run(self.handle, ["/bin/bash", "-c",
                    f"chown agent:agent {_CODEX_HOME}/auth.json && chmod 0600 {_CODEX_HOME}/auth.json"], user="root")
                if protected.exit_code:
                    raise RuntimeError("Could not protect fresh receiver credentials")
            self.prepared = True
        env = self.runtime._worker_env(cwd=self.cwd)
        # Keep Rust build artifacts outside both the task workspace and
        # RESEARCH_DIRECTORY so checkpoint probes/archives stay bounded.
        env.setdefault("CARGO_TARGET_DIR", _CARGO_TARGET_DIR)
        if self.warm_start is not None:
            env["LOOPX_WARM_START"] = f"{_CONTROL}/warm-start.json"
        command = worker_command(env, python=f"{_PYTHON}/bin/python3", source=_SRC,
                                 state_file=_SCHEDULER_STATE, host_timeout=self.turn_timeout,
                                 resume_budget_stop=self.warm_start is not None)
        if self.task_entry == "loopx-planned" and self.warm_start is None:
            env["LOOPX_PLANNING_RESULT"] = "/opt/loopx-benchmark/control/planning-phase-001.json"
            command = [f"{_PYTHON}/bin/python3", "-m", "benchmark.runtime.sforge_entry", *command]
        # Persist the phase deadline for repeated command preparation. Reusing
        # an entry command must never grant another full trial budget.
        deadline = "/opt/loopx-benchmark/control/phase-deadline"
        started = "/opt/loopx-benchmark/control/execution-started"
        if self.warm_start is not None:
            if self.warm_start.deadline_epoch <= time.time():
                raise ValueError("Original checkpoint allowance expired during receiver setup")
            clock = (f"test ! -e {deadline}; printf '%s\\n' {self.warm_start.deadline_epoch} > {deadline}; ")
        else:
            clock = f"test -f {deadline} || echo $(( $(date +%s) + {self.timeout_seconds} )) > {deadline}; "
        if self._config.agent_api_base_url:
            # SForge injects the credential through the container execution
            # environment. Do not duplicate it in the logged shell command.
            env.pop("OPENAI_API_KEY", None)
        exports = " ".join(f"{key}={shlex.quote(value)}" for key, value in env.items())
        # Run once at receiver execution entry, before its phase clock and
        # scheduler. Do not turn route failures into an unknown native request
        # or count setup failure against solver time. Custom API providers keep
        # their own admission path; no observer runs on every heartbeat wake.
        readiness = ""
        if not self._config.agent_api_base_url:
            readiness_options = (f" --total-seconds {self.native_readiness_budget[0]}"
                                 f" --attempt-seconds {self.native_readiness_budget[1]}"
                                 if self.native_readiness_budget is not None else "")
            readiness = (f"env {exports} {shlex.quote(f'{_PYTHON}/bin/python3')} "
                         f"-m benchmark.runtime.codex_readiness{readiness_options}; ")
        return self._execution_command(
            f"set -eu; {readiness}{clock}"
            f"export LOOPX_PHASE_DEADLINE_EPOCH=$(cat {deadline}); "
            f"remaining=$(( LOOPX_PHASE_DEADLINE_EPOCH - $(date +%s) )); "
            f'if test "$remaining" -le 0; then test -f {started}; exit $?; fi; '
            + (f"touch {started}; " if self.task_entry != "loopx-planned" or self.warm_start is not None else "")
            + f"set +e; timeout --signal=TERM --kill-after=30 ${{remaining}}s env {exports} {shlex.join(command)}; "
            f"phase_rc=$?; if test $phase_rc -eq 124 && test -f {started} "
            '&& test "$(date +%s)" -ge "$LOOPX_PHASE_DEADLINE_EPOCH"; then exit 0; fi; exit $phase_rc',
            execution_start_marker=started,
        )

    def _warm_command(self, action, *, user="agent"):
        env = self.runtime._worker_env(cwd=self.cwd)
        env["CODEX_HOME"] = _CODEX_HOME
        result = asyncio.run(self.environment.exec(
            f"{_PYTHON}/bin/python3 -m benchmark.runtime.sforge_warm_start {action} "
            f"--declaration {_CONTROL}/warm-start.json"
            + (f" > {_CONTROL}/checkpoint-context.json" if action == "context" else ""),
            env=env, user=user))
        if result.return_code:
            raise RuntimeError("Checkpoint receiver " + action + " failed: " + result.stdout[-2000:])
        if action == "context":
            # The transport combines stderr with stdout; native CLI diagnostics
            # must not corrupt the machine-readable receipt.
            receipt = asyncio.run(self.environment.exec(
                f"cat {_CONTROL}/checkpoint-context.json", env=env, user=user))
            if receipt.return_code:
                raise RuntimeError("Checkpoint context receipt is unavailable")
            value = json.loads(receipt.stdout)
            (self.log_dir / "checkpoint-context.json").write_text(json.dumps(value))
            return value

    def _install_workspace_instructions(self):
        """Preserve task instructions and verify the policy before model entry."""
        self._append_workspace_policy("<!-- EdgeBench native feedback policy -->", self.workspace_instructions)

    def _install_restored_research_instructions(self):
        from benchmark.edgebench.prompts import research_artifact_instructions
        # Preserve the sealed task instructions and earlier feedback policy.
        # Only the runner-owned storage location changes in this continuation;
        # the original checkpoint remains untouched and independently verifiable.
        self._append_workspace_policy("<!-- EdgeBench restored research storage -->",
            "For this continuation, the following research storage instructions "
            "replace earlier workspace-storage guidance. Existing implementation and "
            "research artifacts are retained.\n\n" + research_artifact_instructions(checkpoint=True))

    def _append_workspace_policy(self, marker: str, policy: str):
        path = shlex.quote(str(PurePosixPath(self.cwd) / "AGENTS.md"))
        block = f"\n\n{marker}\n\n{policy}"
        check = f"test ! -L {path} && {{ test ! -e {path} || test -f {path}; }}"
        read = asyncio.run(self.environment.exec(f"{check} && {{ test ! -f {path} || cat {path}; }}"))
        if read.return_code:
            raise RuntimeError("Workspace AGENTS.md must be a readable regular file or absent")
        if marker in read.stdout and not read.stdout.endswith(block):
            raise RuntimeError("Workspace AGENTS.md has conflicting or partial feedback instructions")
        expected = read.stdout if read.stdout.endswith(block) else read.stdout + block
        if expected != read.stdout:
            written = asyncio.run(self.environment.exec(
                f"{check} && printf '%s' {shlex.quote(block)} >> {path}"))
            if written.return_code:
                raise RuntimeError("Could not append workspace feedback instructions")
        observed = asyncio.run(self.environment.exec(f"cat {path}"))
        if observed.return_code or observed.stdout != expected:
            raise RuntimeError("Workspace feedback instruction readback failed")
        (self.log_dir / "workspace-AGENTS.md").write_text(observed.stdout)
        self.instructions_installed = True

    def _execution_command(self, command, *, execution_start_marker=None):
        if getattr(self, "backend", None) is not None:
            self.backend.execution_command = command
            self.backend.execution_start_marker = execution_start_marker
        if self.feedback == "best-only":
            self.backend.start_feedback(self.handle)
        return command
