from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..capabilities.benchmark_toolkit.experiment_identity import ARM_ROLE_CHOICES
from ..capabilities.benchmark_toolkit import (
    admit_benchmark_case,
    build_benchmark_adaptive_concurrency_policy,
    build_benchmark_concurrency_config,
    build_benchmark_concurrency_status,
    configure_benchmark_concurrency_envelope,
    default_benchmark_concurrency_envelope_path,
    probe_benchmark_resource_headroom,
    read_benchmark_concurrency_envelope,
    release_benchmark_case,
    render_benchmark_concurrency_markdown,
    render_benchmark_resource_headroom_markdown,
    tune_benchmark_concurrency_target,
)
from ..registry import atomic_write_json

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]], None
]
OutputFormat = Callable[[argparse.Namespace], str]

BENCHMARK_CONCURRENCY_PROJECT_COMMANDS = {
    "concurrency-status",
    "concurrency-configure",
    "concurrency-admit",
    "concurrency-release",
    "concurrency-tune",
    "terminal-reconcile",
}
BENCHMARK_CONCURRENCY_COMMANDS = BENCHMARK_CONCURRENCY_PROJECT_COMMANDS | {
    "resource-headroom-probe",
}


def _render_terminal_markdown(payload: dict[str, object]) -> str:
    row = payload.get("row", {})
    return "\n".join([
        "# Benchmark Terminal Reconciliation", "",
        f"- Run: `{row.get('run_id')}`",
        f"- Status: `{row.get('status')}`",
        f"- Preview: `{payload.get('dry_run')}`",
        f"- Board readback verified: `{payload.get('board_readback_verified')}`",
        f"- Slot readback verified: `{payload.get('slot_readback_verified')}`",
        f"- Released: `{payload.get('released')}`",
        f"- Already released: `{payload.get('already_released')}`", "",
    ])


def _add_location_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--goal-id", required=True)
    parser.add_argument(
        "--project",
        help="Explicit project root. Defaults to the registry goal repository.",
    )
    parser.set_defaults(benchmark_concurrency_parser=parser)


def _add_execute_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Write project-local domain state. Without this flag, preview only.",
    )
    parser.add_argument(
        "--agent-id",
        help="Optional public-safe actor id recorded only in lock-holder diagnostics.",
    )


def register_benchmark_concurrency_commands(
    benchmark_subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    status_parser = benchmark_subparsers.add_parser(
        "concurrency-status",
        help="Read the project-local benchmark concurrency envelope.",
    )
    add_subcommand_format(status_parser)
    _add_location_arguments(status_parser)

    configure_parser = benchmark_subparsers.add_parser(
        "concurrency-configure",
        help="Preview or configure combined baseline and test case concurrency.",
    )
    add_subcommand_format(configure_parser)
    _add_location_arguments(configure_parser)
    configure_parser.add_argument("--max-active-cases", required=True, type=int)
    configure_parser.add_argument(
        "--target-active-cases",
        type=int,
        help="Desired active occupancy; defaults to the hard maximum.",
    )
    configure_parser.add_argument("--max-baseline-cases", type=int)
    configure_parser.add_argument("--max-test-cases", type=int)
    configure_parser.add_argument("--reserved-test-cases", type=int, default=0)
    configure_parser.add_argument(
        "--require-resource-headroom-receipt",
        action="store_true",
        help=(
            "Fail closed unless each new admission supplies a fresh typed resource "
            "headroom receipt."
        ),
    )
    _add_execute_argument(configure_parser)

    admit_parser = benchmark_subparsers.add_parser(
        "concurrency-admit",
        help="Atomically reserve one configured benchmark case slot before launch.",
    )
    add_subcommand_format(admit_parser)
    _add_location_arguments(admit_parser)
    admit_parser.add_argument("--run-id", required=True)
    admit_parser.add_argument("--case-id", required=True)
    admit_parser.add_argument(
        "--arm-role",
        required=True,
        choices=ARM_ROLE_CHOICES,
    )
    admit_parser.add_argument(
        "--resource-headroom-json",
        help=(
            "Public-safe benchmark_resource_headroom_receipt_v0 JSON path, or - "
            "for stdin. Required when the configured envelope enables the gate."
        ),
    )
    _add_execute_argument(admit_parser)

    release_parser = benchmark_subparsers.add_parser(
        "concurrency-release",
        help="Release one active benchmark case slot after a terminal transition.",
    )
    add_subcommand_format(release_parser)
    _add_location_arguments(release_parser)
    release_parser.add_argument("--run-id", required=True)
    _add_execute_argument(release_parser)

    terminal_parser = benchmark_subparsers.add_parser(
        "terminal-reconcile",
        help="Write a bound provider terminal result, then release its original admission.",
    )
    add_subcommand_format(terminal_parser)
    _add_location_arguments(terminal_parser)
    terminal_parser.add_argument(
        "--request-json", required=True,
        help="Host-owned terminal proof with admission_receipt, identity and terminal; never solver input.",
    )
    _add_execute_argument(terminal_parser)

    tune_parser = benchmark_subparsers.add_parser(
        "concurrency-tune",
        help="Adapt desired occupancy within the operator-owned hard ceiling.",
    )
    add_subcommand_format(tune_parser)
    _add_location_arguments(tune_parser)
    tune_parser.add_argument(
        "--feedback-json",
        required=True,
        help="Public-safe benchmark_concurrency_feedback_v0 JSON path, or - for stdin.",
    )
    tune_parser.add_argument(
        "--resource-headroom-json",
        help="Fresh benchmark_resource_headroom_receipt_v0 JSON path.",
    )
    tune_parser.add_argument("--minimum-target-active-cases", type=int, default=1)
    tune_parser.add_argument("--increase-step", type=int, default=1)
    tune_parser.add_argument("--decrease-step", type=int, default=1)
    tune_parser.add_argument(
        "--saturated-healthy-windows-required", type=int, default=2
    )
    _add_execute_argument(tune_parser)

    probe_parser = benchmark_subparsers.add_parser(
        "resource-headroom-probe",
        help=(
            "Probe host memory/swap saturation, runner-resolved storage roots, "
            "file descriptors, and process headroom into a public-safe receipt."
        ),
    )
    add_subcommand_format(probe_parser)
    probe_parser.set_defaults(benchmark_concurrency_parser=probe_parser)
    probe_parser.add_argument(
        "--persistent-path",
        help="Runner-resolved persistent artifact/worktree storage path.",
    )
    probe_parser.add_argument(
        "--temporary-path",
        help="Runner-resolved temporary scratch storage path.",
    )
    probe_parser.add_argument(
        "--provider-capacity-state",
        choices=("sufficient", "insufficient", "unresolved"),
        help="Optional caller-verified provider capacity check state.",
    )
    probe_parser.add_argument("--ttl-seconds", type=int, default=300)
    probe_parser.add_argument(
        "--min-available-memory-bytes", type=int, default=4 * (1 << 30)
    )
    probe_parser.add_argument("--max-swap-used-ratio", type=float, default=0.85)
    probe_parser.add_argument(
        "--min-macos-memory-free-percent", type=int, default=20
    )
    probe_parser.add_argument(
        "--min-persistent-free-bytes", type=int, default=10 * (1 << 30)
    )
    probe_parser.add_argument(
        "--min-temporary-free-bytes", type=int, default=5 * (1 << 30)
    )
    probe_parser.add_argument("--min-file-descriptors", type=int, default=256)
    probe_parser.add_argument("--min-process-headroom", type=int, default=64)
    probe_parser.add_argument(
        "--output",
        help="Optional output path to atomically write the receipt JSON.",
    )
    probe_parser.add_argument(
        "--require-sufficient",
        action="store_true",
        help="Exit with status 2 unless every emitted check is sufficient.",
    )


_MAX_BENCHMARK_JSON_BYTES = 16 * 1024 * 1024


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _validate_non_empty_text(value: str | None, *, flag: str) -> str | None:
    if value is None:
        return None
    if not value.strip() or _has_control_chars(value):
        raise ValueError(f"{flag} must be a non-empty value without control characters")
    return value


def _expand_non_empty_path(raw: str, *, flag: str) -> Path:
    if not raw.strip() or _has_control_chars(raw):
        raise ValueError(f"{flag} must be a non-empty path without control characters")
    try:
        return Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} contains an unexpandable home directory") from exc


def _read_bounded_stdin_bytes(max_bytes: int = _MAX_BENCHMARK_JSON_BYTES) -> bytes:
    binary_stdin = getattr(sys.stdin, "buffer", None)
    if binary_stdin is not None:
        raw = bytes(binary_stdin.read(max_bytes + 1))
    else:
        raw = sys.stdin.read(max_bytes + 1).encode("utf-8")
    if len(raw) > max_bytes:
        raise ValueError("stdin JSON input exceeds maximum allowed size")
    return raw


def _read_bounded_regular_file_bytes(
    raw_path: str,
    *,
    flag: str,
    max_bytes: int = _MAX_BENCHMARK_JSON_BYTES,
) -> bytes:
    expanded = _expand_non_empty_path(raw_path, flag=flag)
    try:
        st = os.lstat(expanded)
    except FileNotFoundError as exc:
        raise ValueError(f"{flag} does not exist") from exc
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag} cannot be accessed") from exc

    if stat.S_ISLNK(st.st_mode):
        try:
            target_st = os.stat(expanded)
        except FileNotFoundError as exc:
            raise ValueError(f"{flag} is a broken symlink") from exc
        except NotADirectoryError as exc:
            raise ValueError(f"{flag} parent path must be a directory") from exc
        except OSError as exc:
            raise ValueError(f"{flag} cannot be accessed") from exc
        if not stat.S_ISREG(target_st.st_mode):
            raise ValueError(f"{flag} must be a regular file")
    elif not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{flag} must be a regular file")

    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(expanded, open_flags)
    except OSError as exc:
        raise ValueError(f"{flag} cannot be read") from exc
    try:
        fd_stat = os.fstat(fd)
        if not stat.S_ISREG(fd_stat.st_mode):
            raise ValueError(f"{flag} must be a regular file")
        with os.fdopen(fd, "rb") as stream:
            fd = -1
            raw = stream.read(max_bytes + 1)
    except ValueError:
        raise
    except OSError as exc:
        raise ValueError(f"{flag} cannot be read") from exc
    finally:
        if fd >= 0:
            os.close(fd)

    if len(raw) > max_bytes:
        raise ValueError(f"{flag} exceeds maximum allowed size")
    return raw


def _validate_writable_output_path(raw_path: str) -> Path:
    expanded = _expand_non_empty_path(raw_path, flag="--output")
    try:
        st = os.lstat(expanded)
    except FileNotFoundError:
        for ancestor in expanded.parents:
            try:
                anc_st = os.lstat(ancestor)
            except FileNotFoundError:
                continue
            except NotADirectoryError as exc:
                raise ValueError("--output parent path must be a directory") from exc
            except OSError as exc:
                raise ValueError("--output cannot be accessed") from exc
            if stat.S_ISLNK(anc_st.st_mode):
                try:
                    target_st = os.stat(ancestor)
                except FileNotFoundError as exc:
                    raise ValueError("--output parent path is a broken symlink") from exc
                except OSError as exc:
                    raise ValueError("--output cannot be accessed") from exc
                if not stat.S_ISDIR(target_st.st_mode):
                    raise ValueError("--output parent path must be a directory")
            elif not stat.S_ISDIR(anc_st.st_mode):
                raise ValueError("--output parent path must be a directory")
            break
        return expanded
    except NotADirectoryError as exc:
        raise ValueError("--output parent path must be a directory") from exc
    except OSError as exc:
        raise ValueError("--output cannot be accessed") from exc

    if stat.S_ISLNK(st.st_mode):
        try:
            target_st = os.stat(expanded)
        except FileNotFoundError as exc:
            raise ValueError("--output is a broken symlink") from exc
        except OSError as exc:
            raise ValueError("--output cannot be accessed") from exc
        if not stat.S_ISREG(target_st.st_mode):
            raise ValueError("--output must be a regular file")
    elif not stat.S_ISREG(st.st_mode):
        raise ValueError("--output must be a regular file")
    return expanded


def _read_json_argument(value: str, *, flag: str = "JSON input") -> Any:
    raw = (
        _read_bounded_stdin_bytes()
        if value == "-"
        else _read_bounded_regular_file_bytes(value, flag=flag)
    )
    return json.loads(raw.decode("utf-8-sig"))


def _tune_payload(args: argparse.Namespace, *, path: Path) -> dict[str, Any]:
    if args.feedback_json == "-" and args.resource_headroom_json == "-":
        raise ValueError("only one JSON input may use stdin")
    feedback = _read_json_argument(args.feedback_json, flag="--feedback-json")
    resource_headroom_receipt = (
        _read_json_argument(args.resource_headroom_json, flag="--resource-headroom-json")
        if args.resource_headroom_json is not None
        else None
    )
    policy = build_benchmark_adaptive_concurrency_policy(
        minimum_target_active_cases=args.minimum_target_active_cases,
        increase_step=args.increase_step,
        decrease_step=args.decrease_step,
        saturated_healthy_windows_required=args.saturated_healthy_windows_required,
    )
    return tune_benchmark_concurrency_target(
        path,
        policy=policy,
        feedback=feedback,
        resource_headroom_receipt=resource_headroom_receipt,
        execute=args.execute,
        agent_id=args.agent_id,
    )


def handle_benchmark_concurrency_command(
    args: argparse.Namespace,
    *,
    project: Path | None,
    print_payload: PrintPayload,
    output_format: OutputFormat,
) -> int | None:
    if args.benchmark_command not in BENCHMARK_CONCURRENCY_COMMANDS:
        return None
    if args.benchmark_command == "resource-headroom-probe":
        try:
            persistent_path = (
                str(_expand_non_empty_path(args.persistent_path, flag="--persistent-path"))
                if args.persistent_path is not None
                else None
            )
            temporary_path = (
                str(_expand_non_empty_path(args.temporary_path, flag="--temporary-path"))
                if args.temporary_path is not None
                else None
            )
            output_path = (
                _validate_writable_output_path(args.output)
                if args.output is not None
                else None
            )
            probe_payload = probe_benchmark_resource_headroom(
                persistent_path=persistent_path,
                temporary_path=temporary_path,
                provider_capacity_state=args.provider_capacity_state,
                ttl_seconds=args.ttl_seconds,
                min_available_memory_bytes=args.min_available_memory_bytes,
                max_swap_used_ratio=args.max_swap_used_ratio,
                min_macos_memory_free_percent=args.min_macos_memory_free_percent,
                min_persistent_free_bytes=args.min_persistent_free_bytes,
                min_temporary_free_bytes=args.min_temporary_free_bytes,
                min_file_descriptors=args.min_file_descriptors,
                min_process_headroom=args.min_process_headroom,
            )
            if output_path is not None:
                atomic_write_json(output_path, probe_payload)
        except (OSError, RuntimeError, TypeError, ValueError):
            args.benchmark_concurrency_parser.error(
                "invalid benchmark resource headroom probe input"
            )
        print_payload(
            probe_payload,
            output_format(args),
            render_benchmark_resource_headroom_markdown,
        )
        checks = probe_payload.get("checks")
        all_sufficient = (
            isinstance(checks, list)
            and bool(checks)
            and all(
                isinstance(item, dict) and item.get("state") == "sufficient"
                for item in checks
            )
        )
        return 0 if (all_sufficient or not args.require_sufficient) else 2
    try:
        if project is None:
            raise ValueError("benchmark project route is required")
        _validate_non_empty_text(args.goal_id, flag="--goal-id")
        _validate_non_empty_text(getattr(args, "agent_id", None), flag="--agent-id")
        path = default_benchmark_concurrency_envelope_path(
            project=project,
            goal_id=args.goal_id,
        )
        if args.benchmark_command == "concurrency-status":
            payload: dict[str, Any] = build_benchmark_concurrency_status(
                read_benchmark_concurrency_envelope(path)
            )
        elif args.benchmark_command == "concurrency-configure":
            config = build_benchmark_concurrency_config(
                max_active_cases=args.max_active_cases,
                target_active_cases=args.target_active_cases,
                max_baseline_cases=args.max_baseline_cases,
                max_test_cases=args.max_test_cases,
                reserved_test_cases=args.reserved_test_cases,
                require_resource_headroom_receipt=(
                    args.require_resource_headroom_receipt
                ),
            )
            payload = configure_benchmark_concurrency_envelope(
                path,
                config,
                execute=args.execute,
                agent_id=args.agent_id,
            )
        elif args.benchmark_command == "concurrency-admit":
            _validate_non_empty_text(args.run_id, flag="--run-id")
            _validate_non_empty_text(args.case_id, flag="--case-id")
            resource_headroom_receipt = None
            if args.resource_headroom_json is not None:
                resource_headroom_receipt = _read_json_argument(
                    args.resource_headroom_json,
                    flag="--resource-headroom-json",
                )
            payload = admit_benchmark_case(
                path,
                run_id=args.run_id,
                case_id=args.case_id,
                arm_role=args.arm_role,
                execute=args.execute,
                agent_id=args.agent_id,
                resource_headroom_receipt=resource_headroom_receipt,
            )
        elif args.benchmark_command == "concurrency-release":
            _validate_non_empty_text(args.run_id, flag="--run-id")
            payload = release_benchmark_case(
                path,
                run_id=args.run_id,
                execute=args.execute,
                agent_id=args.agent_id,
            )
        elif args.benchmark_command == "terminal-reconcile":
            from ..capabilities.benchmark_toolkit.terminal_followthrough import reconcile_benchmark_terminal

            request = _read_json_argument(args.request_json, flag="--request-json")
            if not isinstance(request, dict) or set(request) != {"admission_receipt", "identity", "terminal"}:
                raise ValueError("invalid benchmark terminal request")
            payload = reconcile_benchmark_terminal(
                project=project, goal_id=args.goal_id, **request,
                execute=args.execute, agent_id=args.agent_id,
            )
        else:
            payload = _tune_payload(args, path=path)
        payload["goal_id"] = args.goal_id
        payload["path_recorded"] = False
    except (OSError, RuntimeError, TypeError, ValueError):
        args.benchmark_concurrency_parser.error(
            "terminal reconciliation did not complete; check input and runtime, then retry the original proof"
            if args.benchmark_command == "terminal-reconcile"
            else "invalid benchmark concurrency envelope input"
        )
    renderer = (_render_terminal_markdown if args.benchmark_command == "terminal-reconcile"
                else render_benchmark_concurrency_markdown)
    print_payload(payload, output_format(args), renderer)
    return 0 if payload.get("ok") is not False else 2
