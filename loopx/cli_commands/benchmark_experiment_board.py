from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..capabilities.benchmark_toolkit import (
    BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
    BenchmarkExperimentBoardValidationError,
    benchmark_experiment_board_row_key,
    build_benchmark_experiment_board,
    default_benchmark_experiment_board_path,
    preview_benchmark_experiment_board_reconcile,
    preview_benchmark_experiment_board_upsert,
    read_benchmark_experiment_board_rows,
    render_benchmark_experiment_board_markdown,
    upsert_benchmark_experiment_board_row,
)

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]], None
]
OutputFormat = Callable[[argparse.Namespace], str]

BENCHMARK_EXPERIMENT_BOARD_COMMANDS = {
    "experiment-board-show",
    "experiment-board-reconcile",
    "experiment-board-upsert",
}


def _row_key(row: dict[str, Any]) -> tuple[str, str, str, str]:
    key = benchmark_experiment_board_row_key(row)
    return (
        key["benchmark_id"],
        key["study_id"],
        key["case_id"],
        key["run_id"],
    )


_MAX_EXPERIMENT_BOARD_JSON_BYTES = 16 * 1024 * 1024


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


def _validate_existing_regular_file(
    raw_path: str,
    *,
    flag: str,
    max_bytes: int = _MAX_EXPERIMENT_BOARD_JSON_BYTES,
) -> tuple[Path, bytes]:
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
    return expanded, raw


def _read_json_object(path_text: str, *, flag: str = "JSON input") -> dict[str, Any]:
    if path_text == "-":
        binary_stdin = getattr(sys.stdin, "buffer", None)
        if binary_stdin is not None:
            raw_bytes = binary_stdin.read(_MAX_EXPERIMENT_BOARD_JSON_BYTES + 1)
        else:
            raw_bytes = sys.stdin.read(_MAX_EXPERIMENT_BOARD_JSON_BYTES + 1).encode("utf-8")
        if len(raw_bytes) > _MAX_EXPERIMENT_BOARD_JSON_BYTES:
            raise ValueError("stdin JSON input exceeds maximum allowed size")
    else:
        _, raw_bytes = _validate_existing_regular_file(path_text, flag=flag)
    payload = json.loads(raw_bytes.decode("utf-8-sig"))
    if not isinstance(payload, dict):
        raise TypeError("benchmark experiment board JSON input must be an object")
    return payload


def _add_board_location_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--goal-id", required=True)
    parser.add_argument(
        "--project",
        help="Explicit project root. Defaults to the registry goal repository.",
    )
    parser.add_argument("--benchmark-id")
    parser.add_argument("--study-id")
    parser.set_defaults(benchmark_experiment_board_parser=parser)


def register_benchmark_experiment_board_commands(
    benchmark_subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    show_parser = benchmark_subparsers.add_parser(
        "experiment-board-show",
        help="Read the project-local public-safe benchmark experiment board.",
    )
    add_subcommand_format(show_parser)
    _add_board_location_arguments(show_parser)
    show_parser.add_argument(
        "--four-arm-contract-json",
        help=(
            "Optional compact benchmark_four_arm_contract_v0 JSON. When present, "
            "project qualified conditional effects and difference-in-differences."
        ),
    )

    upsert_parser = benchmark_subparsers.add_parser(
        "experiment-board-upsert",
        help="Preview or upsert one compact benchmark run row into the experiment board.",
    )
    add_subcommand_format(upsert_parser)
    _add_board_location_arguments(upsert_parser)
    upsert_parser.add_argument(
        "--row-json",
        required=True,
        help="Compact benchmark_experiment_board_row_v0 JSON path, or - for stdin.",
    )
    upsert_parser.add_argument(
        "--include-board",
        action="store_true",
        help=(
            "Return the full board projection (legacy response) instead of the "
            "default affected row and write receipt. Board filters apply to this projection."
        ),
    )
    upsert_parser.add_argument(
        "--execute",
        action="store_true",
        help="Write project-local domain state. Without this flag, preview only.",
    )

    reconcile_parser = benchmark_subparsers.add_parser(
        "experiment-board-reconcile",
        help="Preview or reconcile provider board shards into the canonical board.",
    )
    add_subcommand_format(reconcile_parser)
    _add_board_location_arguments(reconcile_parser)
    reconcile_parser.add_argument(
        "--source-ledger",
        action="append",
        required=True,
        help=(
            "Provider-owned public-safe experiment-board JSONL path. Repeat for "
            "multiple shards."
        ),
    )
    reconcile_parser.add_argument(
        "--execute",
        action="store_true",
        help="Write project-local domain state. Without this flag, preview only.",
    )


def _board_payload(
    *,
    rows: list[dict[str, Any]],
    benchmark_id: str | None,
    study_id: str | None,
    four_arm_contract: dict[str, Any] | None,
) -> dict[str, Any]:
    return build_benchmark_experiment_board(
        rows,
        benchmark_id=benchmark_id,
        study_id=study_id,
        four_arm_contract=four_arm_contract,
    )


def _render_upsert_receipt(payload: dict[str, object]) -> str:
    return "\n".join([
        "# Benchmark experiment row",
        "",
        "```json",
        json.dumps(payload, ensure_ascii=False, indent=2),
        "```",
    ])


def _reconcile_experiment_board(
    args: argparse.Namespace,
    *,
    ledger_path: Path,
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    validated_sources = [
        _validate_existing_regular_file(source_path, flag="--source-ledger")[0]
        for source_path in args.source_ledger
    ]
    source_rows = [
        row
        for source_path in validated_sources
        for row in read_benchmark_experiment_board_rows(source_path)
    ]
    reconciled_rows, reconciliation = preview_benchmark_experiment_board_reconcile(
        rows,
        source_rows,
    )
    if not args.execute:
        return reconciled_rows, {
            **reconciliation,
            "status": "preview_reconciled",
            "write_performed": False,
            "row_count": len(reconciled_rows),
            "path_recorded": False,
            "dry_run": True,
        }

    existing_by_key = {_row_key(row): row for row in rows}
    for row in reconciled_rows:
        if existing_by_key.get(_row_key(row)) != row:
            upsert_benchmark_experiment_board_row(ledger_path, row)
    written_rows = read_benchmark_experiment_board_rows(ledger_path)
    return written_rows, {
        **reconciliation,
        "status": "reconciled",
        "write_performed": bool(
            reconciliation["inserted"] or reconciliation["updated"]
        ),
        "row_count": len(written_rows),
        "path_recorded": False,
        "dry_run": False,
    }


def handle_benchmark_experiment_board_command(
    args: argparse.Namespace,
    *,
    project: Path | None,
    print_payload: PrintPayload,
    output_format: OutputFormat,
) -> int | None:
    if args.benchmark_command not in BENCHMARK_EXPERIMENT_BOARD_COMMANDS:
        return None

    try:
        if project is None:
            raise ValueError("benchmark project route is required")
        _validate_non_empty_text(args.goal_id, flag="--goal-id")
        _validate_non_empty_text(args.benchmark_id, flag="--benchmark-id")
        _validate_non_empty_text(args.study_id, flag="--study-id")
        ledger_path = default_benchmark_experiment_board_path(
            project=project,
            goal_id=args.goal_id,
        )
        rows = read_benchmark_experiment_board_rows(ledger_path)
        write: dict[str, Any] | None = None
        if args.benchmark_command == "experiment-board-upsert":
            row = _read_json_object(args.row_json, flag="--row-json")
            if args.execute:
                receipt = upsert_benchmark_experiment_board_row(ledger_path, row)
                affected_row = receipt["row"]
                if args.include_board:
                    rows = read_benchmark_experiment_board_rows(ledger_path)
                write = {
                    **receipt["write"],
                    "dry_run": False,
                }
            else:
                rows, preview_status = preview_benchmark_experiment_board_upsert(
                    rows, row
                )
                affected_row = next(item for item in rows if _row_key(item) == _row_key(row))
                write = {
                    "status": f"preview_{preview_status}",
                    "write_performed": False,
                    "row_count": len(rows),
                    "path_recorded": False,
                    "dry_run": True,
                }
            if not args.include_board:
                payload = {
                    "ok": True,
                    "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
                    "goal_id": args.goal_id,
                    "path_recorded": False,
                    "row": affected_row,
                    "write": write,
                    "read_hint": (
                        "Use this row and receipt for the update decision. For comparisons, "
                        "use experiment-board-show with the same route and relevant "
                        "--benchmark-id/--study-id; --include-board restores the full upsert response."
                    ),
                }
                print_payload(payload, output_format(args), _render_upsert_receipt)
                return 0
        elif args.benchmark_command == "experiment-board-reconcile":
            rows, write = _reconcile_experiment_board(
                args,
                ledger_path=ledger_path,
                rows=rows,
            )
        four_arm_arg = getattr(args, "four_arm_contract_json", None)
        payload = _board_payload(
            rows=rows,
            benchmark_id=args.benchmark_id,
            study_id=args.study_id,
            four_arm_contract=(
                _read_json_object(four_arm_arg, flag="--four-arm-contract-json")
                if four_arm_arg is not None
                else None
            ),
        )
        payload["goal_id"] = args.goal_id
        payload["path_recorded"] = False
        if write is not None:
            payload["write"] = write
    except BenchmarkExperimentBoardValidationError as exc:
        args.benchmark_experiment_board_parser.error(str(exc))
    except (OSError, RuntimeError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        args.benchmark_experiment_board_parser.error(
            "invalid benchmark experiment board input"
        )
    print_payload(
        payload, output_format(args), render_benchmark_experiment_board_markdown
    )
    return 0
