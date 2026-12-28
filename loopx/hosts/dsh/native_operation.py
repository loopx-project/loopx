"""Explicitly opted-in SDK-owned operation host for managed Turns.

The ordinary DSH adapter/default plugin remain unchanged. This internal host
requires an admitted Todo request and explicit compiled module. It preserves
SDK stdio ownership and delegates all operation decisions to the existing owner.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import ExitStack
from importlib import import_module
import importlib.metadata
import json
import threading
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any
from collections.abc import Mapping

if TYPE_CHECKING:
    from ...control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
    from .operation_connection import DshOperationConnection

_LAZY_IMPORTS: dict[str, tuple[str, str | None]] = {
    "build_result": ("loopx.hosts.dsh.turn_host_adapter", "build_result"),
    "build_sdk_config": ("loopx.hosts.dsh.turn_host_adapter", "build_sdk_config"),
    "normalize_runner_outcome": ("loopx.hosts.dsh.turn_host_adapter", "normalize_runner_outcome"),
    "parse_model_json": ("loopx.hosts.dsh.turn_host_adapter", "parse_model_json"),
    "render_prompt": ("loopx.hosts.dsh.turn_host_adapter", "render_prompt"),
    "extract_turn_authority": ("loopx.hosts.dsh.turn_host_adapter", "extract_turn_authority"),
    "terminal_error_reason": ("loopx.hosts.dsh.turn_host_adapter", "terminal_error_reason"),
    "terminal_output_budget_state": ("loopx.hosts.dsh.turn_host_adapter", "terminal_output_budget_state"),
    "FirstPartyHostGoalAdmission": ("loopx.control_plane.goals.first_party_host_admission", "FirstPartyHostGoalAdmission"),
    "resolve_node_executable": ("loopx.control_plane.runtime.node_probe", "resolve_node_executable"),
    "operations": ("loopx.control_plane.turn_driver.managed_operation_host", None),
    "operation_request_source": ("loopx.control_plane.turn_driver.operation_requests", "operation_request_source"),
    "request_reference_instruction": ("loopx.control_plane.turn_driver.operation_requests", "request_reference_instruction"),
    "_lineage": ("loopx.control_plane.turn_driver.codex_sessions", "_lineage"),
    "select_managed_operation_session": ("loopx.control_plane.turn_driver.codex_sessions", "select_managed_operation_session"),
    "valid_dsh_operation_token_limit": ("loopx.hosts.dsh_executor", "valid_dsh_operation_token_limit"),
    "DshOperationConnection": ("loopx.hosts.dsh.operation_connection", "DshOperationConnection"),
    "assert_turn_host_request_version": ("loopx.control_plane.turn_driver.host_candidate", "assert_turn_host_request_version"),
    "BuiltInHostError": ("loopx.control_plane.turn_driver.host_failure", "BuiltInHostError"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = import_module(module_name)
    return module if attr_name is None else getattr(module, attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))

DSH_OPERATION_TRANSPORT = "dsh-native-operation-tools-v0"


def _sdk_runtime_pin(
    runtime_bin: Path | None = None,
) -> tuple[dict[str, Any], tuple[str, str] | None]:
    # The private process handle is fail-closed and qualified against this SDK.
    # A new SDK/runtime version needs its own real-path qualification first.
    sdk = importlib.metadata.distribution("deepseek-harness-sdk")
    if runtime_bin is not None:
        entry = runtime_bin.resolve(strict=True)
        package = entry.parent.parent
        manifest = json.loads((package / "package.json").read_text(encoding="utf-8"))
        modules = package.parent.parent
        if (
            sdk.version != "0.2.1a3"
            or manifest.get("name") != "@deepseek-ai/dsh"
            or manifest.get("version") != "0.2.1-alpha.3"
            or entry != package / "lib" / "bin.js"
            or modules.name != "node_modules"
        ):
            raise ValueError("explicit DSH operation runtime is not qualified")
        executable = _resolve("resolve_node_executable")()
        if executable is None:
            raise ValueError("explicit DSH operation runtime requires Node")
        node = Path(executable).resolve(strict=True)
        closure = hashlib.sha256()
        for path in sorted(modules.rglob("*")):
            if not path.is_file():
                continue
            if not path.resolve().is_relative_to(modules):
                raise ValueError("DSH runtime closure contains an external file")
            closure.update(str(path.relative_to(modules)).encode() + b"\0")
            closure.update(bytes.fromhex(_digest(path)))
        return {
            "versions": {
                "deepseek-harness-sdk": sdk.version,
                "@deepseek-ai/dsh": manifest["version"],
            },
            "sdk_files": {
                str(path): _digest(Path(str(sdk.locate_file(path))))
                for path in sdk.files or ()
                if str(path).startswith("deepseek_harness/")
                and str(path).endswith(".py")
            },
            "launch_files": {
                str(entry): _digest(entry),
                str(node): _digest(node),
            },
            "npm_closure_sha256": closure.hexdigest(),
        }, (str(node), str(entry))
    # Optional SDK distributions are untyped; their executable/files are pinned
    # below and exercised through the real native transport qualification.
    from deepseek_harness_runtime import resolve_bundled_launch_args  # type: ignore

    versions = {
        name: importlib.metadata.version(name)
        for name in ("deepseek-harness-sdk", "deepseek-harness-runtime-bin")
    }
    if set(versions.values()) != {"0.1.5rc1"}:
        raise ValueError(
            "DSH operation process adapter requires a qualified SDK/runtime version"
        )
    launch = resolve_bundled_launch_args()
    files = [Path(item).resolve() for item in launch if Path(item).is_file()]
    if not files:
        raise ValueError("DSH runtime executable pin is unavailable")
    return {
        "versions": versions,
        "launch_files": {str(path): _digest(path) for path in files},
    }, None


def _operation_sdk_harness(
    config: dict[str, Any], explicit_launch: tuple[str, str] | None,
) -> Any:
    from deepseek_harness import DeepSeekHarness, DeepSeekHarnessConfig  # type: ignore

    sdk_config = DeepSeekHarnessConfig(**config)
    if explicit_launch is None:
        return DeepSeekHarness(sdk_config)
    # The qualified SDK normally executes the npm entry's env-node shebang.
    # Its explicit argv bypasses default launch preparation, so carry the same
    # home, profile and ordered patches into the pinned Node process.
    sdk_config.env["DSH_HOME"] = sdk_config.dsh_home
    patch_args = tuple(arg for patch in sdk_config.patches for arg in ("--patch", patch))
    return DeepSeekHarness(
        sdk_config,
        _launch_args=(*explicit_launch, "--profile", sdk_config.profile, *patch_args),
    )


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_owned_operation_patch(module: Path, socket_path: Path) -> Path:
    """Write paired loader files; the caller owns their directory and lifetime."""
    wrapper = socket_path.parent / "operation.mjs"
    wrapper.write_text(
        "import {apply} from " + json.dumps(module.as_uri()) + ";\n"
        "export const name='loopx-owned-operation';\n"
        "export const inject=['agents','tools','sessionProjections'];\n"
        "export function applyOwned(ctx) { apply(ctx,{socketPath:"
        + json.dumps(str(socket_path))
        + "}); }\n"
        "export {applyOwned as apply};\n",
        encoding="utf-8",
    )
    owned_patch = socket_path.parent / "operation.patch.yml"
    owned_patch.write_text(
        "- insert:\n    - id: loopx-owned-operation\n      name: "
        + json.dumps(wrapper.as_uri())
        + "\n",
        encoding="utf-8",
    )
    return owned_patch


def _run_dsh_operation_host(
    request: Mapping[str, Any],
    *,
    runtime_root: Path,
    registry_path: Path,
    project: Path,
    dsh_home: Path,
    operation_module: Path,
    provider: str,
    model: str,
    reasoning_effort: str,
    max_tokens: int,
    timeout_seconds: float = 120,
    cordis: Path | None = None,
    source_route: Mapping[str, str] | None = None,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    confirmed_operation_id: str | None = None,
    operation_request_file: Path | None = None,
    operation_request_sha256: str | None = None,
    on_notification: Any = None,
    runtime_bin: Path | None = None,
    env: Mapping[str, str] | None = None,
    owner: NativeDshOperationHost,
) -> dict[str, Any]:
    """One owned SDK run; final prose cannot create an operation outcome."""
    ops = _resolve("operations")
    _resolve("assert_turn_host_request_version")(request)
    authority = _resolve("extract_turn_authority")(request, include_session_lineage=True)
    if not all(
        isinstance(value, str) and value
        for value in (provider, model, reasoning_effort)
    ):
        raise ValueError("an explicit DSH operation profile is required")
    if (
        type(max_tokens) is not int
        or not _resolve("valid_dsh_operation_token_limit")(max_tokens)
        or not 0 < timeout_seconds <= 600
    ):
        raise ValueError("DSH operation run requires bounded token and time budgets")
    lineage = _resolve("_lineage")(request, checked_lineage=(authority["_session_lineage"]
                                   if "work_contract" in request else None))
    module = operation_module.resolve(strict=True)
    patch = cordis.resolve(strict=True) if cordis else None
    request_source = _resolve("operation_request_source")(operation_request_file, operation_request_sha256)
    runtime_pin, explicit_launch = _sdk_runtime_pin(runtime_bin)
    profile: dict[str, Any] = {
        "transport": DSH_OPERATION_TRANSPORT,
        "provider": provider,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "max_tokens": max_tokens,
        "workspace": str(project.resolve()),
        "dsh_home": str(dsh_home.resolve()),
        "module": {
            "path": str(module),
            "sha256": _digest(module),
            "package_js": {
                path.name: _digest(path)
                for path in sorted(module.parent.glob("*.js"))
                if path.is_file()
            },
        },
        "patch": {"path": str(patch), "sha256": _digest(patch)} if patch else None,
        "runtime": runtime_pin,
    }
    if env is not None:
        # CLI-owned credentials stay out of state. Bind an explicitly resolved
        # endpoint without serializing its potentially private URL.
        profile["provider_endpoint_sha256"] = hashlib.sha256(
            env.get("DEEPSEEK_BASE_URL", "").encode()
        ).hexdigest()
    if request_source is not None:
        profile["operation_request"] = request_source.profile(source_route)
    profile_digest = hashlib.sha256(
        json.dumps(profile, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    selection = _resolve("select_managed_operation_session")(
        runtime_root, request=request, lineage=lineage, host="dsh",
        transport=DSH_OPERATION_TRANSPORT, profile_digest=profile_digest, model=model,
        reasoning_effort=reasoning_effort, goal_admission=goal_admission,
    )
    binding = selection.binding
    can_restore = profile["runtime"]["versions"]["deepseek-harness-sdk"] == "0.2.1a3"
    if binding and owner.session_id is None and not can_restore:
        raise ValueError(
            "DSH SDK cannot resume a persisted session in a new process; retain the owned connection or qualify upstream resume"
        )
    session_id = binding["session_id"] if binding else "loopx-dsh-" + uuid.uuid4().hex
    if owner.session_id is not None and owner.session_id != session_id:
        raise ValueError("an owned DSH connection cannot switch session identity")
    route = ops.operation_executor_route(
        lineage, host="dsh", session_id=session_id, profile_digest=profile_digest,
    )
    ops.require_confirmed_operation_resume(
        runtime_root=runtime_root, registry_path=registry_path, request=request,
        lineage=lineage, binding=binding, host="dsh", profile_digest=profile_digest,
        model=model, reasoning_effort=reasoning_effort,
        confirmed_operation_id=confirmed_operation_id,
    )
    continuations: list[dict[str, Any]] = []

    def native_start(host_turn_id: str) -> None:
        ops.record_operation_start(
            runtime_root=runtime_root, registry_path=registry_path,
            continuations=continuations, route=route, model=model,
            reasoning_effort=reasoning_effort, host_turn_id=host_turn_id,
            turn_key=request["turn_key"],
        )

    native_profile = {
        "provider": provider,
        "model": model,
        "reasoning_effort": reasoning_effort,
    }
    owner.on_start = native_start
    if owner.connection is None:
        connection = owner.resources.enter_context(
            _resolve("DshOperationConnection")(
                session_id,
                native_profile,
                on_start=lambda turn: owner.native_start(turn),
            )
        )
        owner.connection = connection
        owner.session_id = session_id
        owned_patch = _write_owned_operation_patch(module, connection.path)
        config = _resolve("build_sdk_config")(
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
            workspace=project.resolve(),
            dsh_home=dsh_home.resolve(),
            max_tokens=max_tokens,
            cordis=patch,
            runtime_bin=explicit_launch[1] if explicit_launch else None,
            request_timeout_seconds=timeout_seconds,
            env=env,
        )
        config["patches"] = (*config.get("patches", ()), str(owned_patch))
        harness = owner.resources.enter_context(
            _operation_sdk_harness(config, explicit_launch)
        )
        owner.harness = harness
        process = getattr(harness.client, "_proc", None)
        if process is None or process.poll() is not None:
            raise ValueError("SDK owned process handle is unavailable")
        connection.bind(process.pid, owner.handle)
        if binding:
            # Official restore rejects absent/unreadable/occupied sessions. It
            # sends no prompt and never creates a replacement identity.
            harness.resume_session(session_id)
    connection, harness = owner.connection, owner.harness
    if harness is None or connection is None:
        raise ValueError("owned DSH connection is unavailable")
    process = getattr(harness.client, "_proc", None)
    if process is None or process.poll() is not None:
        raise ValueError("SDK owned process handle is unavailable")
    handler = ops.operation_tool_handler(
        runtime_root=runtime_root,
        registry_path=registry_path,
        lineage=lineage,
        session_id=session_id,
        profile_digest=profile_digest,
        model=model,
        reasoning_effort=reasoning_effort,
        source_route=source_route,
        goal_admission=goal_admission,
        host="dsh",
        frozen_request=(request_source.bind(request, lineage=lineage,
            session_id=session_id, profile_digest=profile_digest)
            if request_source is not None else None),
    )

    selection.store(session_id)
    owner.handler = handler
    continuations.extend(ops.operation_continuations(
        runtime_root=runtime_root, registry_path=registry_path, lineage=lineage,
        route=route, goal_ref=request.get("goal_ref"),
    ))

    def observe(notification: Any) -> None:
        connection.observe(notification)
        if on_notification is not None:
            on_notification(notification)

    prompt = _resolve("render_prompt")(authority) + (
        "\nUse loopx_operation for context/pending/prepare/inspect/consume/report. "
        "Prepare creates only a canonical proposal and may run before human confirmation. "
        "Only first successful consume with execution_allowed=true permits the exact domain effect. "
        "Consumed or unknown submissions require original evidence reconciliation, never retry. "
        "Final prose is not an operation outcome. Do not invent missing terms.\n"
        "Canonical locators for this binding: "
        + json.dumps(continuations, sort_keys=True)
        + _resolve("request_reference_instruction")(request_source is not None)
    )
    timer = threading.Timer(timeout_seconds, owner.close)
    timer.daemon = True
    timer.start()
    try:
        outcome = _resolve("normalize_runner_outcome")(
            harness.run(prompt, session_id=session_id, on_notification=observe)
        )
    finally:
        timer.cancel()
    if (
        _resolve("terminal_error_reason")(outcome) is not None
        or _resolve("terminal_output_budget_state")(outcome) is not None
    ):
        raise _resolve("BuiltInHostError")(
            "dsh_operation_native_turn_failed",
            failure_kind="unknown",
            recovery_kind="resume_session",
        )
    return _resolve("build_result")(request, _resolve("parse_model_json")(outcome["final_response"]))


class NativeDshOperationHost:
    """Own one SDK connection across separately admitted Turns.

    No background scheduler or approval store. SDK 0.1.5rc1 requires a retained
    connection; the qualified explicit runtime uses the official restore API.
    """

    def __init__(self) -> None:
        self.resources = ExitStack()
        self.connection: DshOperationConnection | None = None
        self.harness: Any = None
        self.session_id: str | None = None
        self.handler: Callable[[str, Any, dict[str, Any]], dict[str, Any]] | None = None
        self.on_start: Any = None
        self._entered = False
        self._lock = threading.Lock()

    def __enter__(self) -> NativeDshOperationHost:
        if self._entered or self.session_id is not None:
            raise ValueError("owned DSH host cannot be reopened")
        self._entered = True
        return self

    def run(self, request: Mapping[str, Any], **options: Any) -> dict[str, Any]:
        if not self._entered or not self._lock.acquire(blocking=False):
            raise ValueError("owned DSH host is closed or already running")
        try:
            return self._run(request, **options)
        except BaseException:
            # Failed initialization/restore must not leave a reusable client
            # whose next prompt could create an un-restored session instead.
            self.close()
            raise
        finally:
            self.handler = None
            self.on_start = None
            self._lock.release()

    def _run(self, request: Mapping[str, Any], **options: Any) -> dict[str, Any]:
        return _run_dsh_operation_host(request, owner=self, **options)

    def handle(self, *args: Any) -> dict[str, Any]:
        if not self._entered or self.handler is None:
            raise ValueError("no active admitted DSH Turn")
        return self.handler(*args)

    def native_start(self, turn: str) -> None:
        if not self._entered or self.on_start is None:
            raise ValueError("no active admitted DSH Turn")
        self.on_start(turn)

    def close(self) -> None:
        self._entered = False
        self.handler = None
        self.on_start = None
        self.resources.close()

    def __exit__(self, *_args: Any) -> None:
        self.close()
