from __future__ import annotations

import argparse
import os
import stat
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
import sys

from .repository import (
    RepositoryChangeWindowError,
    expand_user_path,
    read_bounded_regular_file_bytes,
)


MAX_REGISTRY_FILE_BYTES = 16 * 1024 * 1024
MAX_HOOK_STDIN_BYTES = 16 * 1024 * 1024


AddFormat = Callable[[argparse.ArgumentParser], None]
FormatSelector = Callable[..., str]
PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]], None
]


def _repo_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo-path",
        default=None,
        help="Git worktree whose repository policy or pending change is inspected.",
    )


def _execute_argument(parser: argparse.ArgumentParser, *, action: str) -> None:
    parser.add_argument(
        "--execute",
        action="store_true",
        help=f"Apply the {action}; preview is the default.",
    )


def register_repository_change_window_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    from .git_hook import EnforcementLevel

    parser = subparsers.add_parser(
        "change-window",
        help="Gate repository changes and retain global references to blocked unmerged work.",
    )
    commands = parser.add_subparsers(dest="change_window_command", required=True)

    install = commands.add_parser(
        "install",
        help="Preview or install the repository-local Git-hook provider.",
    )
    add_subcommand_format(install)
    _repo_argument(install)
    install.add_argument("--timezone", default="Asia/Shanghai")
    install.add_argument(
        "--blocked-weekday",
        action="append",
        default=[],
        help="Blocked local weekday. Repeat; defaults to mon through fri.",
    )
    install.add_argument("--blocked-start", default="10:00")
    install.add_argument("--blocked-end", default="21:00")
    install.add_argument(
        "--enforcement-level",
        choices=tuple(item.value for item in EnforcementLevel),
        default=EnforcementLevel.HOOK_ONLY.value,
        help=(
            "Local enforcement strength. `reference_guard` also protects new commit "
            "ref updates that `git commit --no-verify` cannot skip."
        ),
    )
    install.add_argument(
        "--replace",
        action="store_true",
        help="Replace an installed policy only after provider drift and policy are reviewed.",
    )
    _execute_argument(install, action="provider installation")

    status = commands.add_parser(
        "status",
        help="Read provider installation, policy, current decision, and hook health.",
    )
    add_subcommand_format(status)
    _repo_argument(status)

    verify = commands.add_parser(
        "verify",
        help="Verify the repository provider or one globally recorded pending change.",
    )
    add_subcommand_format(verify)
    _repo_argument(verify)
    verify.add_argument("--change-id")

    uninstall = commands.add_parser(
        "uninstall",
        help="Preview or remove the provider and restore the previous hook route.",
    )
    add_subcommand_format(uninstall)
    _repo_argument(uninstall)
    _execute_argument(uninstall, action="provider removal")

    record = commands.add_parser(
        "record",
        help="Preview or register a durable public-safe reference to unmerged work.",
    )
    add_subcommand_format(record)
    _repo_argument(record)
    record.add_argument("--change-id")
    record.add_argument("--goal-id")
    record.add_argument("--todo-id")
    record.add_argument("--pr-ref")
    record.add_argument("--write-scope", action="append", default=[])
    record.add_argument("--validation-ref", action="append", default=[])
    record.add_argument("--supersedes")
    _execute_argument(record, action="pending-change ledger write")

    reconcile = commands.add_parser(
        "reconcile",
        help=(
            "Inventory dirty linked worktrees during a blocked window and repair "
            "missing global pending-change records."
        ),
    )
    add_subcommand_format(reconcile)
    _repo_argument(reconcile)
    reconcile.add_argument(
        "--all-linked-worktrees",
        action="store_true",
        help=(
            "Scan every linked worktree in the repository. The default reconciles "
            "only --repo-path so routine writeback stays bounded."
        ),
    )
    _execute_argument(reconcile, action="linked-worktree pending-change reconciliation")

    list_parser = commands.add_parser(
        "list",
        help="List unresolved or terminal pending changes from the shared runtime ledger.",
    )
    add_subcommand_format(list_parser)
    list_parser.add_argument(
        "--state", choices=("open", "resolved", "all"), default="open"
    )
    list_parser.add_argument("--repository-id")

    resolve = commands.add_parser(
        "resolve",
        help="Preview or append a typed merged, superseded, or abandoned resolution.",
    )
    add_subcommand_format(resolve)
    resolve.add_argument("--change-id", required=True)
    resolve.add_argument(
        "--resolution",
        choices=("merged", "superseded", "abandoned"),
        required=True,
    )
    resolve.add_argument("--evidence", required=True)
    resolve.add_argument("--superseded-by")
    _execute_argument(resolve, action="pending-change resolution")

    hook = commands.add_parser(
        "hook",
        help="Internal managed Git-hook entrypoint; use install/status/verify for lifecycle operations.",
    )
    add_subcommand_format(hook)
    _repo_argument(hook)
    hook.add_argument(
        "--event",
        choices=(
            "pre-commit",
            "pre-push",
            "reference-transaction",
            "ssh-transport",
        ),
        required=True,
    )
    hook.add_argument("hook_args", nargs=argparse.REMAINDER)

    hook_runtime = commands.add_parser(
        "hook-runtime",
        help="Report the typed runtime contract used by managed Git hooks.",
    )
    add_subcommand_format(hook_runtime)


def _require_non_blank_flag(flag: str, value: str) -> str:
    if "\0" in value:
        raise RepositoryChangeWindowError(f"{flag} must not contain NUL bytes")
    if not value.strip():
        raise RepositoryChangeWindowError(f"{flag} must not be empty")
    return value


def _validate_optional_flag(flag: str, value: str | None) -> str | None:
    if value is None:
        return None
    return _require_non_blank_flag(flag, value)


def _resolve_repo_path(value: str | Path | None) -> Path:
    if value is None:
        return Path(".")
    return expand_user_path(value, field="--repo-path")


def _validate_directory_target(path: Path, *, field: str) -> None:
    try:
        lstat_result = os.lstat(path)
    except FileNotFoundError:
        return
    except NotADirectoryError as exc:
        raise RepositoryChangeWindowError(
            f"{field} has a non-directory parent path"
        ) from exc
    except OSError as exc:
        raise RepositoryChangeWindowError(f"{field} cannot be accessed") from exc

    if stat.S_ISLNK(lstat_result.st_mode):
        try:
            target_stat = os.stat(path)
        except FileNotFoundError as exc:
            raise RepositoryChangeWindowError(
                f"{field} is a dangling symlink"
            ) from exc
        except OSError as exc:
            raise RepositoryChangeWindowError(f"{field} cannot be accessed") from exc
    else:
        target_stat = lstat_result

    if not stat.S_ISDIR(target_stat.st_mode):
        raise RepositoryChangeWindowError(f"{field} must be a directory")


def _runtime_root(
    registry_path: Path,
    runtime_root_arg: str | None,
    *,
    raw_registry_arg: str | Path | None = None,
) -> Path:
    from ...history import load_registry
    from ...paths import resolve_runtime_root, select_default_runtime_root

    expanded_override = (
        expand_user_path(runtime_root_arg, field="--runtime-root")
        if runtime_root_arg is not None
        else None
    )
    override_text = str(expanded_override) if expanded_override is not None else None

    registry_candidate = raw_registry_arg if raw_registry_arg is not None else registry_path
    resolved_registry_path = expand_user_path(registry_candidate, field="--registry")
    raw_registry = read_bounded_regular_file_bytes(
        resolved_registry_path,
        field="--registry",
        max_bytes=MAX_REGISTRY_FILE_BYTES,
    )
    if raw_registry is not None:
        try:
            registry = load_registry(resolved_registry_path)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise RepositoryChangeWindowError(
                "registry file is invalid or unreadable"
            ) from exc
        try:
            resolved = Path(
                resolve_runtime_root(
                    registry,
                    override_text,
                    registry_path=resolved_registry_path,
                )
            )
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise RepositoryChangeWindowError(
                "could not resolve runtime root from registry"
            ) from exc
    else:
        resolved = (
            expanded_override
            if expanded_override is not None
            else select_default_runtime_root()
        )
    _validate_directory_target(resolved, field="--runtime-root")
    return resolved


def render_repository_change_window_markdown(payload: dict[str, object]) -> str:
    lines = [
        "# Repository Change Window",
        "",
        f"- ok: `{str(payload.get('ok')).lower()}`",
        f"- status: `{payload.get('status') or payload.get('transition')}`",
    ]
    for key in (
        "repository_id",
        "change_id",
        "count",
        "dry_run",
        "changed",
        "duplicate",
    ):
        if key in payload:
            lines.append(f"- {key}: `{payload.get(key)}`")
    decision = payload.get("decision")
    if isinstance(decision, dict):
        lines.extend(
            [
                f"- allowed: `{decision.get('allowed')}`",
                f"- next_eligible_at: `{decision.get('next_eligible_at')}`",
            ]
        )
    if payload.get("error"):
        lines.append(f"- error: {payload.get('error')}")
    changes = payload.get("changes")
    if isinstance(changes, list):
        lines.extend(["", "## Pending Changes", ""])
        for item in changes:
            if isinstance(item, dict):
                lines.append(
                    f"- `{item.get('change_id')}` {item.get('repository_id')} "
                    f"`{item.get('branch') or item.get('checkout_id')}` "
                    f"state=`{item.get('state')}`"
                )
    return "\n".join(lines).rstrip() + "\n"


def handle_repository_change_window_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "change-window":
        return None
    from .git_hook import (
        git_hook_provider_status,
        hook_runtime_contract,
        install_git_hook_provider,
        run_git_hook_provider,
        uninstall_git_hook_provider,
        verify_git_hook_provider,
    )
    from .ledger import (
        list_pending_changes,
        reconcile_pending_changes,
        record_pending_change,
        resolve_pending_change,
        verify_pending_change,
    )
    from .policy import build_policy

    try:
        raw_registry_arg = getattr(args, "registry", None)
        runtime_root = _runtime_root(
            registry_path,
            runtime_root_arg,
            raw_registry_arg=raw_registry_arg,
        )
        command = str(args.change_window_command)
        if command == "install":
            repo_path = _resolve_repo_path(args.repo_path)
            timezone_name = _require_non_blank_flag("--timezone", args.timezone)
            blocked_start = _require_non_blank_flag(
                "--blocked-start", args.blocked_start
            )
            blocked_end = _require_non_blank_flag("--blocked-end", args.blocked_end)
            if args.blocked_weekday:
                weekdays = [
                    _require_non_blank_flag("--blocked-weekday", day)
                    for day in args.blocked_weekday
                ]
            else:
                weekdays = ["mon", "tue", "wed", "thu", "fri"]
            payload = install_git_hook_provider(
                repo_path=repo_path,
                policy=build_policy(
                    timezone_name=timezone_name,
                    weekdays=weekdays,
                    blocked_start=blocked_start,
                    blocked_end=blocked_end,
                ),
                enforcement_level=args.enforcement_level,
                replace=bool(args.replace),
                execute=bool(args.execute),
            )
        elif command == "status":
            repo_path = _resolve_repo_path(args.repo_path)
            payload = git_hook_provider_status(repo_path=repo_path)
        elif command == "verify":
            if args.change_id is not None:
                change_id = _require_non_blank_flag("--change-id", args.change_id)
                if args.repo_path is not None:
                    _resolve_repo_path(args.repo_path)
                payload = verify_pending_change(
                    runtime_root=runtime_root,
                    change_id=change_id,
                )
            else:
                repo_path = _resolve_repo_path(args.repo_path)
                payload = verify_git_hook_provider(repo_path=repo_path)
        elif command == "uninstall":
            repo_path = _resolve_repo_path(args.repo_path)
            payload = uninstall_git_hook_provider(
                repo_path=repo_path,
                execute=bool(args.execute),
            )
        elif command == "record":
            repo_path = _resolve_repo_path(args.repo_path)
            record_change_id = _validate_optional_flag("--change-id", args.change_id)
            goal_id = _validate_optional_flag("--goal-id", args.goal_id)
            todo_id = _validate_optional_flag("--todo-id", args.todo_id)
            pr_ref = _validate_optional_flag("--pr-ref", args.pr_ref)
            supersedes = _validate_optional_flag("--supersedes", args.supersedes)
            write_scopes = [
                _require_non_blank_flag("--write-scope", item)
                for item in args.write_scope
            ]
            validation_refs = [
                _require_non_blank_flag("--validation-ref", item)
                for item in args.validation_ref
            ]
            provider = git_hook_provider_status(repo_path=repo_path)
            decision = provider.get("decision")
            if not isinstance(decision, dict):
                observed = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                decision = {
                    "schema_version": "repository_change_window_decision_v0",
                    "allowed": True,
                    "reason": "manual_record_without_installed_provider",
                    "observed_at": observed,
                    "next_eligible_at": observed,
                }
            payload = record_pending_change(
                runtime_root=runtime_root,
                repo_path=repo_path,
                decision=decision,
                source="manual_cli",
                goal_id=goal_id,
                todo_id=todo_id,
                change_id=record_change_id,
                pr_ref=pr_ref,
                write_scopes=write_scopes,
                validation_refs=validation_refs,
                supersedes=supersedes,
                execute=bool(args.execute),
            )
        elif command == "reconcile":
            repo_path = _resolve_repo_path(args.repo_path)
            provider = git_hook_provider_status(repo_path=repo_path)
            decision = provider.get("decision")
            if not provider.get("installed") or not isinstance(decision, dict):
                raise RepositoryChangeWindowError(
                    "pending-change reconciliation requires an installed repository provider"
                )
            payload = reconcile_pending_changes(
                runtime_root=runtime_root,
                repo_path=repo_path,
                decision=decision,
                include_linked_worktrees=bool(args.all_linked_worktrees),
                execute=bool(args.execute),
            )
        elif command == "list":
            repository_id = _validate_optional_flag(
                "--repository-id", args.repository_id
            )
            payload = list_pending_changes(
                runtime_root=runtime_root,
                state=args.state,
                repository_id=repository_id,
            )
        elif command == "resolve":
            change_id = _require_non_blank_flag("--change-id", args.change_id)
            evidence = _require_non_blank_flag("--evidence", args.evidence)
            superseded_by = _validate_optional_flag(
                "--superseded-by", args.superseded_by
            )
            payload = resolve_pending_change(
                runtime_root=runtime_root,
                change_id=change_id,
                resolution=args.resolution,
                evidence=evidence,
                superseded_by=superseded_by,
                execute=bool(args.execute),
            )
        elif command == "hook-runtime":
            payload = hook_runtime_contract()
        elif command == "hook":
            repo_path = _resolve_repo_path(args.repo_path)
            hook_args = list(args.hook_args)
            if hook_args[:1] == ["--"]:
                hook_args = hook_args[1:]
            hook_stdin = sys.stdin.buffer.read(MAX_HOOK_STDIN_BYTES + 1)
            if len(hook_stdin) > MAX_HOOK_STDIN_BYTES:
                raise RepositoryChangeWindowError(
                    f"hook stdin exceeds maximum size of {MAX_HOOK_STDIN_BYTES} bytes"
                )
            payload = run_git_hook_provider(
                repo_path=repo_path,
                runtime_root=runtime_root,
                event=args.event,
                hook_args=hook_args,
                hook_stdin=hook_stdin,
            )
        else:
            raise RepositoryChangeWindowError(
                f"unsupported change-window command `{command}`"
            )
    except RepositoryChangeWindowError as exc:
        payload = {
            "ok": False,
            "schema_version": "repository_change_window_error_v0",
            "status": "error",
            "error": str(exc),
        }
    except OSError as exc:
        payload = {
            "ok": False,
            "schema_version": "repository_change_window_error_v0",
            "status": "error",
            "error": f"filesystem error: {exc.strerror or type(exc).__name__}",
        }
    except RuntimeError:
        payload = {
            "ok": False,
            "schema_version": "repository_change_window_error_v0",
            "status": "error",
            "error": "runtime path resolution failed",
        }
    except (TypeError, ValueError) as exc:
        payload = {
            "ok": False,
            "schema_version": "repository_change_window_error_v0",
            "status": "error",
            "error": str(exc),
        }
    if not (args.change_window_command == "hook"
            and os.environ.get("LOOPX_GIT_HOOK_QUIET_SUCCESS") == "1"
            and payload.get("ok")):
        print_payload(
            payload, output_format(args), render_repository_change_window_markdown
        )
    if args.change_window_command == "hook" and isinstance(
        payload.get("exit_code"), int
    ):
        return int(payload["exit_code"])
    return 0 if payload.get("ok") else 1
