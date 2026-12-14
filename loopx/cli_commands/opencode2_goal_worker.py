from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import os
import secrets
import socketserver
import subprocess
import sys
import tempfile
import threading
from collections import deque
from collections.abc import Callable, Iterable
from contextlib import chdir, nullcontext
from pathlib import Path
from typing import Any, Self

from ..control_plane.runtime.node_probe import (
    MINIMUM_NODE_VERSION_TEXT,
    NODE_BIN_ENV_VAR,
    node_typescript_flags,
    probe_node,
    resolve_node_executable,
)
from ..control_plane.runtime.private_permissions import (
    protect_private_path,
    require_private_path,
)
from ..hosts.opencode2 import worker_source
from ..paths import validate_goal_id_path_segment

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]

_WORKER_LOG_TAIL_LINES = 120
_INTERRUPT_TERMINATE_TIMEOUT_SECONDS = 5.0
_MAX_QUOTA_BRIDGE_LINE_BYTES = 1 * 1024 * 1024
_QUOTA_EVAL_LOCK = threading.Lock()

QuotaEvaluator = Callable[..., dict[str, object]]


def evaluate_goal_quota_in_process(
    *,
    goal_id: str,
    directory: str | None = None,
    agent_id: str | None = None,
    registry_path: str | None = None,
    available_capabilities: Iterable[str] = (),
) -> dict[str, object]:
    """Evaluate `quota should-run` in-process using LoopX's authoritative CLI owner.

    Avoids spawning a cold Python `loopx` subprocess on every OAR Goal Worker cycle
    while preserving 100% single-owner parity (turn-start hooks, Lark inbox, replan
    obligations, validated closure completeness, rollout logs, and host-poll receipts).
    """
    from ..cli_commands.quota import handle_quota_command
    from ..cli_rollout import append_cli_rollout_event
    from ..cli_runtime import _build_selected_parser, resolve_cli_registry

    quota_argv: list[str] = ["--format", "json"]
    if registry_path:
        quota_argv += ["--registry", registry_path]
    quota_argv += [
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--runtime-profile",
        "generic_cli",
        "--include-detail",
        "scheduler",
        "--record-host-poll",
    ]
    if agent_id:
        quota_argv += ["--agent-id", agent_id]
    for capability in available_capabilities:
        if capability:
            quota_argv += ["--available-capability", capability]

    # Match the CLI subprocess cwd and propagate missing/inaccessible worktrees.
    with _QUOTA_EVAL_LOCK, chdir(directory) if directory else nullcontext():
        parsed_args = _build_selected_parser("quota").parse_args(quota_argv)
        resolved_registry, _ = resolve_cli_registry(parsed_args, quota_argv)
        captured: dict[str, object] = {}

        def _capture_payload(
            payload: dict[str, object], *_rest: object
        ) -> None:
            captured.clear()
            captured.update(payload)

        handle_quota_command(
            parsed_args,
            registry_path=resolved_registry,
            runtime_root_arg=getattr(parsed_args, "runtime_root", None),
            print_payload=_capture_payload,
            append_cli_rollout_event=append_cli_rollout_event,
        )
        if not captured:
            raise RuntimeError("in-process quota should-run produced no payload")
        return captured


class _GoalQuotaLoopbackServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        expected_goal_id: str,
        token: str,
        evaluator: QuotaEvaluator,
    ) -> None:
        self.expected_goal_id = expected_goal_id
        self.token = token
        self.evaluator = evaluator
        super().__init__(("127.0.0.1", 0), _GoalQuotaLoopbackHandler)


class _GoalQuotaLoopbackHandler(socketserver.StreamRequestHandler):
    server: _GoalQuotaLoopbackServer

    def handle(self) -> None:
        while True:
            raw_line = self.rfile.readline(_MAX_QUOTA_BRIDGE_LINE_BYTES + 1)
            if not raw_line:
                return
            if len(raw_line) > _MAX_QUOTA_BRIDGE_LINE_BYTES:
                self._write_frame(
                    {
                        "ok": False,
                        "request_id": None,
                        "error": {
                            "code": "request_too_large",
                            "message": "quota bridge request exceeded byte limit",
                        },
                    }
                )
                return
            try:
                parsed: Any = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._write_frame(
                    {
                        "ok": False,
                        "request_id": None,
                        "error": {
                            "code": "invalid_request",
                            "message": "quota bridge request must be valid JSON",
                        },
                    }
                )
                return
            if not isinstance(parsed, dict):
                self._write_frame(
                    {
                        "ok": False,
                        "request_id": None,
                        "error": {
                            "code": "invalid_request",
                            "message": "quota bridge request must be a JSON object",
                        },
                    }
                )
                return
            request_id = parsed.get("request_id")
            token = parsed.get("token")
            if not isinstance(token, str) or not hmac.compare_digest(
                token, self.server.token
            ):
                self._write_frame(
                    {
                        "ok": False,
                        "request_id": request_id,
                        "error": {
                            "code": "unauthorized",
                            "message": "invalid quota bridge token",
                        },
                    }
                )
                return
            goal_id = parsed.get("goal_id")
            if not isinstance(goal_id, str) or goal_id != self.server.expected_goal_id:
                self._write_frame(
                    {
                        "ok": False,
                        "request_id": request_id,
                        "error": {
                            "code": "goal_scope_mismatch",
                            "message": "quota bridge request goal_id does not match worker scope",
                        },
                    }
                )
                if parsed.get("keep_alive") is not True:
                    return
                continue
            directory = parsed.get("directory")
            agent_id = parsed.get("agent_id")
            registry_path = parsed.get("registry_path")
            raw_caps = parsed.get("available_capabilities")
            if directory is not None and (not isinstance(directory, str) or not directory.strip()):
                self._write_frame(
                    {
                        "ok": False,
                        "request_id": request_id,
                        "error": {
                            "code": "invalid_request",
                            "message": "quota bridge request directory must be a non-blank string",
                        },
                    }
                )
                if parsed.get("keep_alive") is not True:
                    return
                continue
            if registry_path is not None and (
                not isinstance(registry_path, str) or not registry_path.strip()
            ):
                self._write_frame(
                    {
                        "ok": False,
                        "request_id": request_id,
                        "error": {
                            "code": "invalid_request",
                            "message": "quota bridge request registry_path must be a non-blank string",
                        },
                    }
                )
                if parsed.get("keep_alive") is not True:
                    return
                continue
            if agent_id is not None and (not isinstance(agent_id, str) or not agent_id.strip()):
                self._write_frame(
                    {
                        "ok": False,
                        "request_id": request_id,
                        "error": {
                            "code": "invalid_request",
                            "message": "quota bridge request agent_id must be a non-blank string",
                        },
                    }
                )
                if parsed.get("keep_alive") is not True:
                    return
                continue
            capabilities = (
                [cap for cap in raw_caps if isinstance(cap, str) and cap.strip()]
                if isinstance(raw_caps, list)
                else []
            )
            try:
                decision = self.server.evaluator(
                    goal_id=goal_id,
                    directory=directory,
                    agent_id=agent_id.strip() if isinstance(agent_id, str) else None,
                    registry_path=registry_path,
                    available_capabilities=capabilities,
                )
            except Exception as exc:  # noqa: BLE001 - isolate evaluator error to wire reply
                self._write_frame(
                    {
                        "ok": False,
                        "request_id": request_id,
                        "error": {
                            "code": "quota_evaluation_failed",
                            "message": str(exc)[:300] or type(exc).__name__,
                        },
                    }
                )
            else:
                self._write_frame(
                    {
                        "ok": True,
                        "request_id": request_id,
                        "decision": decision,
                    }
                )
            if parsed.get("keep_alive") is not True:
                return

    def _write_frame(self, frame: dict[str, object]) -> None:
        encoded = (json.dumps(frame, separators=(",", ":")) + "\n").encode("utf-8")
        self.wfile.write(encoded)
        self.wfile.flush()


class _GoalQuotaLoopbackBridge:
    """Scoped, authenticated loopback NDJSON bridge serving in-process quota decisions."""

    def __init__(
        self,
        *,
        expected_goal_id: str,
        evaluator: QuotaEvaluator | None = None,
    ) -> None:
        self.token = secrets.token_hex(24)
        self._server = _GoalQuotaLoopbackServer(
            expected_goal_id=expected_goal_id,
            token=self.token,
            evaluator=evaluate_goal_quota_in_process if evaluator is None else evaluator,
        )
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
        )

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

    def env_overlay(self) -> dict[str, str]:
        return {
            "LOOPX_OAR_QUOTA_BRIDGE_HOST": "127.0.0.1",
            "LOOPX_OAR_QUOTA_BRIDGE_PORT": str(self.port),
            "LOOPX_OAR_QUOTA_BRIDGE_TOKEN": self.token,
        }


def _private_worker_scope() -> str:
    getuid = getattr(os, "getuid", None)
    if callable(getuid):
        return f"uid-{getuid()}"
    return hashlib.sha256(str(Path.home()).encode("utf-8")).hexdigest()[:16]


def _private_worker_cache_root() -> Path:
    tmp_root = Path(tempfile.gettempdir())
    scope = _private_worker_scope()
    loopx_parent = tmp_root / "loopx"
    preferred = loopx_parent / f"opencode2-goal-worker-{scope}"
    fallback = tmp_root / f"loopx-opencode2-goal-worker-{scope}"
    for candidate, check_parent in ((preferred, True), (fallback, False)):
        try:
            if check_parent:
                if loopx_parent.is_symlink():
                    raise OSError("shared temp parent is a symlink")
                loopx_parent.mkdir(parents=True, exist_ok=True)
            if candidate.is_symlink():
                raise OSError("private worker cache directory is a symlink")
            candidate.mkdir(mode=0o700, exist_ok=True)
            protect_private_path(candidate, directory=True)
            require_private_path(candidate, directory=True)
            return candidate
        except OSError:
            continue
    raise OSError("unable to prepare private opencode2 goal worker cache directory")


def _materialized_worker_path() -> Path:
    cache_root = _private_worker_cache_root()
    target = cache_root / "opencode2-goal-worker.mjs"
    content = worker_source()
    try:
        if target.exists():
            require_private_path(target)
            if target.read_text(encoding="utf-8") == content:
                return target
    except OSError:
        pass
    temporary = cache_root / f"opencode2-goal-worker.mjs.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        temporary.unlink(missing_ok=True)
    except OSError:
        pass
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            protect_private_path(temporary)
            handle.write(content)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    temporary.replace(target)
    protect_private_path(target)
    require_private_path(target)
    return target


def register_opencode2_goal_worker_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> argparse.ArgumentParser:
    parser = subparsers.add_parser(
        "opencode2-goal-worker",
        help=(
            "Drive an OpenCode 2 session as a persistent LoopX goal loop: "
            "quota-gated continuation, backoff waits, and visible stop/pause notices."
        ),
    )
    parser.add_argument("--goal-id", required=True, help="LoopX goal id.")
    parser.add_argument(
        "--directory",
        required=True,
        help="Project directory for the OpenCode 2 session and quota probes.",
    )
    parser.add_argument("--agent-id", help="LoopX agent id to scope quota decisions.")
    parser.add_argument(
        "--capability",
        action="append",
        default=[],
        help="Declared host capability (repeatable).",
    )
    parser.add_argument(
        "--session-id",
        help="Attach to an existing OpenCode 2 session instead of creating one.",
    )
    parser.add_argument(
        "--task-body",
        help="Initial task text; only used for the first prompt of a new session.",
    )
    parser.add_argument("--max-turns", type=int, help="Turn budget (default 10000).")
    parser.add_argument(
        "--max-duration-minutes",
        type=float,
        help="Duration budget in minutes (default 43200 = 30 days).",
    )
    parser.add_argument(
        "--force-resume",
        action="store_true",
        help=(
            "Restart a paused loop. For --engine oar, an unverified in-flight dispatch "
            "is still checked against durable session records first and stays paused if uncertain."
        ),
    )
    parser.add_argument(
        "--discard-uncertain-dispatch",
        action="store_true",
        help=(
            "OAR only: after verifying durable records cannot confirm an unverified in-flight "
            "dispatch, discard it and explicitly authorize re-execution."
        ),
    )
    parser.add_argument(
        "--state-dir",
        help="Override the worker state directory.",
    )
    parser.add_argument(
        "--engine",
        choices=("api", "oar"),
        default="api",
        help="Execution engine: 'api' (default OpenCode 2 HTTP API attach) or 'oar' (unified OAR Goal Worker).",
    )
    parser.add_argument(
        "--runtime",
        help="OAR runtime. New workers default to Codex with workspace-write. Resume uses the saved runtime.",
    )
    parser.add_argument("--model", help="Optional model override when --engine oar is selected.")
    parser.add_argument(
        "--reasoning-effort",
        help="Optional reasoning effort override when --engine oar is selected.",
    )
    return parser


def _oar_goal_worker_script() -> Path:
    return Path(__file__).resolve().parents[1] / "control_plane" / "oar" / "goal_worker.ts"


def _expand_non_blank_path(raw: object, flag: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{flag} must not be blank.")
    if "\x00" in raw:
        raise ValueError(f"{flag} must not contain NUL bytes.")
    try:
        return Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be expanded.") from exc


def _validate_existing_directory_flag(raw: object, flag: str) -> str:
    path = _expand_non_blank_path(raw, flag)
    try:
        if path.is_symlink() and not path.exists():
            raise ValueError(
                f"{flag} must be an existing directory, not a broken symbolic link."
            )
        if not path.exists():
            raise ValueError(f"{flag} must be an existing directory.")
        if not path.is_dir():
            raise ValueError(f"{flag} must be an existing directory, not a file.")
    except OSError as exc:
        raise ValueError(f"{flag} is not an accessible directory.") from exc
    return str(path)


def _validate_parent_directories(path: Path, flag: str) -> None:
    for parent in path.parents:
        if parent.is_symlink() and not parent.is_dir():
            raise ValueError(
                f"{flag} parent path must be a directory, not a broken or non-directory symbolic link."
            )
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"{flag} parent path must be a directory, not a file.")


def _validate_directory_target_flag(raw: object, flag: str) -> str:
    path = _expand_non_blank_path(raw, flag)
    try:
        if path.is_symlink() and not path.is_dir():
            raise ValueError(
                f"{flag} must be a directory path, not a broken or non-directory symbolic link."
            )
        if path.exists() and not path.is_dir():
            raise ValueError(f"{flag} must be a directory path, not a file.")
        _validate_parent_directories(path, flag)
    except OSError as exc:
        raise ValueError(f"{flag} is not a valid directory path.") from exc
    return str(path)


def _validate_file_target_flag(raw: object, flag: str) -> str:
    path = _expand_non_blank_path(raw, flag)
    try:
        if path.is_symlink() and not path.exists():
            raise ValueError(f"{flag} must be a file path, not a broken symbolic link.")
        if path.is_dir():
            raise ValueError(f"{flag} must be a file path, not a directory.")
        _validate_parent_directories(path, flag)
    except OSError as exc:
        raise ValueError(f"{flag} is not a valid file path.") from exc
    return str(path)


def _validate_optional_text_flag(
    raw: object, flag: str, *, preserve_whitespace: bool = False
) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{flag} must not be blank.")
    if "\x00" in raw:
        raise ValueError(f"{flag} must not contain NUL bytes.")
    return raw if preserve_whitespace else raw.strip()


def _validate_worker_args(args: argparse.Namespace) -> dict[str, object]:
    raw_engine = getattr(args, "engine", "api")
    engine = "api" if raw_engine is None else str(raw_engine).strip().lower()
    if engine not in {"api", "oar"}:
        raise ValueError("--engine must be 'api' or 'oar'.")

    discard_uncertain = bool(getattr(args, "discard_uncertain_dispatch", False))
    raw_runtime = getattr(args, "runtime", None)
    raw_model = getattr(args, "model", None)
    raw_reasoning_effort = getattr(args, "reasoning_effort", None)
    if engine != "oar":
        if discard_uncertain:
            raise ValueError("--discard-uncertain-dispatch is only supported with --engine oar.")
        if raw_runtime is not None:
            raise ValueError("--runtime is only supported with --engine oar.")
        if raw_model is not None:
            raise ValueError("--model is only supported with --engine oar.")
        if raw_reasoning_effort is not None:
            raise ValueError("--reasoning-effort is only supported with --engine oar.")

    raw_goal_id = getattr(args, "goal_id", "")
    if isinstance(raw_goal_id, str) and "\x00" in raw_goal_id:
        raise ValueError("--goal-id must not contain NUL bytes.")
    goal_id = validate_goal_id_path_segment(str(raw_goal_id or ""))
    directory = _validate_existing_directory_flag(getattr(args, "directory", None), "--directory")
    raw_registry = getattr(args, "registry", None)
    registry = (
        _validate_file_target_flag(raw_registry, "--registry")
        if raw_registry is not None
        else None
    )
    raw_state_dir = getattr(args, "state_dir", None)
    state_dir = (
        _validate_directory_target_flag(raw_state_dir, "--state-dir")
        if raw_state_dir is not None
        else None
    )
    agent_id = _validate_optional_text_flag(getattr(args, "agent_id", None), "--agent-id")
    session_id = _validate_optional_text_flag(getattr(args, "session_id", None), "--session-id")
    task_body = _validate_optional_text_flag(
        getattr(args, "task_body", None), "--task-body", preserve_whitespace=True
    )
    runtime = _validate_optional_text_flag(raw_runtime, "--runtime")
    model = _validate_optional_text_flag(raw_model, "--model")
    reasoning_effort = _validate_optional_text_flag(raw_reasoning_effort, "--reasoning-effort")

    raw_capabilities = getattr(args, "capability", None) or []
    capabilities: list[str] = []
    for raw_cap in raw_capabilities:
        validated_cap = _validate_optional_text_flag(raw_cap, "--capability")
        assert validated_cap is not None
        capabilities.append(validated_cap)

    max_turns = getattr(args, "max_turns", None)
    if max_turns is not None and (
        isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns < 1
    ):
        raise ValueError("--max-turns must be a positive integer.")

    max_duration_minutes = getattr(args, "max_duration_minutes", None)
    if max_duration_minutes is not None and (
        isinstance(max_duration_minutes, bool)
        or not isinstance(max_duration_minutes, (int, float))
        or not math.isfinite(max_duration_minutes)
        or max_duration_minutes <= 0
    ):
        raise ValueError("--max-duration-minutes must be a positive number.")

    return {
        "engine": engine,
        "discard_uncertain": discard_uncertain,
        "goal_id": goal_id,
        "directory": directory,
        "registry": registry,
        "state_dir": state_dir,
        "agent_id": agent_id,
        "session_id": session_id,
        "task_body": task_body,
        "runtime": runtime,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "capabilities": capabilities,
        "max_turns": max_turns,
        "max_duration_minutes": max_duration_minutes,
        "force_resume": bool(getattr(args, "force_resume", False)),
    }


def handle_opencode2_goal_worker_command(
    args: argparse.Namespace, print_payload: PrintPayload
) -> int:
    try:
        validated = _validate_worker_args(args)
    except ValueError as exc:
        payload: dict[str, object] = {
            "ok": False,
            "schema_version": "loopx_opencode2_worker_error_v0",
            "error_kind": "invalid_argument",
            "reason": str(exc),
        }
        print_payload(payload, args.format, _render_worker_markdown)
        return 1

    engine = str(validated["engine"])
    discard_uncertain = bool(validated["discard_uncertain"])
    goal_id = str(validated["goal_id"])
    directory = str(validated["directory"])
    registry = validated["registry"]
    state_dir = validated["state_dir"]
    agent_id = validated["agent_id"]
    session_id = validated["session_id"]
    task_body = validated["task_body"]
    runtime = validated["runtime"]
    model = validated["model"]
    reasoning_effort = validated["reasoning_effort"]
    capabilities = validated["capabilities"]
    max_turns = validated["max_turns"]
    max_duration_minutes = validated["max_duration_minutes"]
    force_resume = bool(validated["force_resume"])

    if engine == "oar" or os.environ.get(NODE_BIN_ENV_VAR, "").strip(" \t"):
        probe = probe_node()
        node_executable = probe.executable
        if not probe.ready or not node_executable:
            payload = {
                "ok": False,
                "schema_version": "loopx_opencode2_worker_error_v0",
                "error_kind": probe.diagnostic_code or "node_unavailable",
                "reason": probe.failure_message,
                "minimum_node_version": MINIMUM_NODE_VERSION_TEXT,
                "detected_node_version": probe.version,
            }
            if probe.recommended_action:
                payload["recommended_action"] = probe.recommended_action
            print_payload(payload, args.format, _render_worker_markdown)
            return 1
    else:
        node_executable = resolve_node_executable() or "node"
    if engine == "oar":
        node_args = [
            node_executable,
            "--no-warnings",
            "--experimental-sqlite",
            "--experimental-strip-types",
            *node_typescript_flags(),
            str(_oar_goal_worker_script()),
            "--goal-id",
            goal_id,
            "--directory",
            directory,
        ]
        if isinstance(runtime, str):
            node_args += ["--runtime", runtime]
        if isinstance(model, str):
            node_args += ["--model", model]
        if isinstance(reasoning_effort, str):
            node_args += ["--reasoning-effort", reasoning_effort]
        if discard_uncertain:
            node_args.append("--discard-uncertain-dispatch")
    else:
        worker_path = _materialized_worker_path()
        node_args = [
            node_executable,
            str(worker_path),
            "--goal-id",
            goal_id,
            "--directory",
            directory,
        ]
    if isinstance(agent_id, str):
        node_args += ["--agent-id", agent_id]
    if isinstance(registry, str):
        node_args += ["--registry", registry]
    if isinstance(capabilities, list):
        for capability in capabilities:
            node_args += ["--capability", str(capability)]
    if isinstance(session_id, str):
        node_args += ["--session-id", session_id]
    if isinstance(task_body, str):
        node_args += ["--task-body", task_body]
    if max_turns is not None:
        node_args += ["--max-turns", str(max_turns)]
    if max_duration_minutes is not None:
        node_args += ["--max-duration-minutes", str(max_duration_minutes)]
    if force_resume:
        node_args.append("--force-resume")
    if isinstance(state_dir, str):
        node_args += ["--state-dir", state_dir]

    from ..extensions.process_runtime import no_console_creationflags

    # Respect an explicit LOOPX_BIN override (used by custom launchers and tests);
    # otherwise serve authoritative quota decisions in-process over loopback so
    # goal_worker.ts never spawns a cold Python CLI subprocess per cycle.
    use_quota_bridge = engine == "oar" and not os.environ.get("LOOPX_BIN", "").strip()
    bridge_context = (
        _GoalQuotaLoopbackBridge(expected_goal_id=goal_id)
        if use_quota_bridge
        else nullcontext(None)
    )
    with bridge_context as quota_bridge:
        popen_kwargs: dict[str, object] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "creationflags": no_console_creationflags(),
        }
        if quota_bridge is not None:
            child_env = os.environ.copy()
            child_env.update(quota_bridge.env_overlay())
            popen_kwargs["env"] = child_env
        try:
            process = subprocess.Popen(node_args, **popen_kwargs)  # type: ignore[call-overload]
        except FileNotFoundError:
            payload = {
                "ok": False,
                "schema_version": "loopx_opencode2_worker_error_v0",
                "error_kind": "node_unavailable",
                "reason": "node is required to run the OpenCode 2 goal worker.",
            }
            print_payload(payload, args.format, _render_worker_markdown)
            return 1

        tail_lines: deque[str] = deque(maxlen=_WORKER_LOG_TAIL_LINES)

        def _drain(stream: Iterable[str] | None) -> None:
            if stream is None:
                return
            for line in stream:
                print(line, end="", file=sys.stderr, flush=True)
                tail_lines.append(line.rstrip("\r\n"))

        stderr_thread = threading.Thread(
            target=_drain, args=(process.stderr,), daemon=True
        )
        stderr_thread.start()
        try:
            stdout, _ = process.communicate()
        except KeyboardInterrupt:
            process.terminate()
            try:
                process.wait(timeout=_INTERRUPT_TERMINATE_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            stderr_thread.join(timeout=1)
            interrupt_payload: dict[str, object] = {
                "ok": False,
                "schema_version": "loopx_opencode2_worker_result_v0",
                "operation": "opencode2_goal_worker",
                "exit_code": 130,
                "reason": "interrupted by the operator",
            }
            print_payload(interrupt_payload, args.format, _render_worker_markdown)
            return 130
        stderr_thread.join(timeout=5)
    worker_log_tail = "\n".join(tail_lines)
    stdout_text = (stdout or "").strip()
    try:
        parsed = json.loads(stdout_text) if stdout_text else None
    except json.JSONDecodeError:
        parsed = None
    if not isinstance(parsed, dict) or parsed.get("operation") != "opencode2_goal_worker":
        payload = {
            "ok": False,
            "schema_version": "loopx_opencode2_worker_result_v0",
            "operation": "opencode2_goal_worker",
            "exit_code": process.returncode,
            "error_kind": "worker_result_missing",
            "reason": (
                "the worker exited without a result payload; the driver did "
                "not start or was interrupted, do not treat this as success"
            ),
        }
        if stdout_text:
            payload["raw_stdout"] = stdout_text[-800:]
        if worker_log_tail:
            payload["worker_log_tail"] = worker_log_tail[-1200:]
        print_payload(payload, args.format, _render_worker_markdown)
        return 1
    ok = process.returncode == 0 and parsed.get("ok", True) is not False
    payload = {
        "schema_version": "loopx_opencode2_worker_result_v0",
        "operation": "opencode2_goal_worker",
    }
    payload.update(parsed)
    payload["ok"] = ok
    payload["exit_code"] = process.returncode
    if worker_log_tail:
        payload["worker_log_tail"] = worker_log_tail[-1200:]
    print_payload(payload, args.format, _render_worker_markdown)
    return 0 if ok else (process.returncode or 1)


def _render_worker_markdown(payload: dict[str, object]) -> str:
    result = payload.get("result")
    kind = result.get("kind", "error") if isinstance(result, dict) else "error"
    lines = [
        "# LoopX OpenCode 2 goal worker",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- exit_code: `{payload.get('exit_code')}`",
        f"- outcome: `{kind}`",
    ]
    if payload.get("error_kind"):
        lines.append(f"- error_kind: `{payload['error_kind']}`")
    if payload.get("reason"):
        lines.append(f"- reason: {payload['reason']}")
    if payload.get("worker_log_tail"):
        lines += ["", "## Worker log tail", "```", str(payload["worker_log_tail"]), "```"]
    return "\n".join(lines)
