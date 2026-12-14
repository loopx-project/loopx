"""CLI grammar and repair hints; the typed lease owner still admits effects."""
from __future__ import annotations

import argparse
import shlex
from pathlib import Path

from ..command_invocation import cli_option_args, loopx_cli_argv
from ..control_plane.projects.registry_codec import load_registry
from ..paths import registry_project_root


LEASE_OPTION_FIELDS = (
    ("--owner", "owner"), ("--idempotency-key", "idempotency_key"),
    ("--new-owner", "new_owner"), ("--new-idempotency-key", "new_idempotency_key"),
    ("--transfer-claim", "transfer_claim"), ("--ttl-seconds", "ttl_seconds"),
    ("--write-scope", "write_scopes"), ("--write-worktree", "write_worktree"),
    ("--expected-version", "expected_version"),
)
_IDENTITY_FIELDS = frozenset({"owner", "idempotency_key"})
LEASE_ACTION_FIELDS = {
    "acquire": _IDENTITY_FIELDS | {"ttl_seconds", "write_scopes", "write_worktree", "expected_version"},
    "renew": _IDENTITY_FIELDS | {"ttl_seconds", "expected_version"},
    "transfer": _IDENTITY_FIELDS | {"new_owner", "new_idempotency_key", "transfer_claim", "ttl_seconds", "expected_version"},
    "release": _IDENTITY_FIELDS | {"expected_version"},
    "inspect": frozenset(),
}


def _supplied(value: object) -> bool:
    # An explicit zero CAS or blank string is caller input, not an absent flag.
    return value is not None and value is not False and value != []


def _present(value: object) -> bool:
    # An explicit zero CAS is input, not an absent flag. Never weaken it.
    if not _supplied(value):
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def expand_non_blank_path(value: str | Path | None, flag: str) -> Path | None:
    if value is None:
        return None
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must not be empty or whitespace-only")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory expansion failed") from exc


def require_directory_candidate(path: Path, label: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{label} must not be a broken symlink")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{label} must be a directory")
    for ancestor in path.parents:
        if ancestor.is_symlink() and not ancestor.exists():
            raise ValueError(f"{label} must not traverse a broken symlink")
        if ancestor.exists() and not ancestor.is_dir():
            raise ValueError(f"{label} must be a directory")
    return path


def validate_task_lease_cli_inputs(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
) -> tuple[Path, str | None, str | None]:
    raw_registry = getattr(args, "registry", None)
    if raw_registry is not None and not str(raw_registry).strip():
        raise ValueError("--registry must not be empty or whitespace-only")
    effective_registry = expand_non_blank_path(registry_path, "--registry")
    assert effective_registry is not None
    if effective_registry.is_symlink() and not effective_registry.exists():
        raise ValueError("--registry must not be a broken symlink")
    if effective_registry.exists() and effective_registry.is_dir():
        raise ValueError("--registry must be a file, not a directory")
    require_directory_candidate(effective_registry.parent, "--registry parent")

    validated_runtime_root: str | None = None
    if runtime_root_arg is not None:
        expanded_runtime = expand_non_blank_path(runtime_root_arg, "--runtime-root")
        assert expanded_runtime is not None
        anchored_runtime = (
            expanded_runtime
            if expanded_runtime.is_absolute()
            else registry_project_root(effective_registry) / expanded_runtime
        )
        require_directory_candidate(anchored_runtime, "--runtime-root")
        validated_runtime_root = str(anchored_runtime)

    raw_scopes = getattr(args, "write_scopes", None)
    if raw_scopes is not None:
        for item in raw_scopes:
            if not str(item).strip():
                raise ValueError("--write-scope must not be empty or whitespace-only")

    validated_worktree: str | None = None
    raw_worktree = getattr(args, "write_worktree", None)
    if raw_worktree is not None:
        expanded_worktree = expand_non_blank_path(raw_worktree, "--write-worktree")
        assert expanded_worktree is not None
        require_directory_candidate(expanded_worktree, "--write-worktree")
        validated_worktree = str(expanded_worktree)

    return effective_registry, validated_runtime_root, validated_worktree


def validate_registry_common_runtime_root(registry_path: Path) -> None:
    if not registry_path.exists():
        return
    registry = load_registry(registry_path)
    if "common_runtime_root" not in registry or registry["common_runtime_root"] is None:
        return
    raw_common = registry["common_runtime_root"]
    if not isinstance(raw_common, str) or not raw_common.strip():
        raise ValueError("common_runtime_root must be a non-empty string")
    expanded = expand_non_blank_path(raw_common, "common_runtime_root")
    assert expanded is not None
    anchored = (
        expanded
        if expanded.is_absolute()
        else registry_project_root(registry_path) / expanded
    )
    require_directory_candidate(anchored, "common_runtime_root")


class TaskLeaseArgumentError(ValueError):
    def __init__(self, *, missing: list[str], unsupported: list[str]) -> None:
        self.missing = missing
        self.unsupported = unsupported
        parts = []
        if missing:
            parts.append("requires " + ", ".join(missing))
        if unsupported:
            parts.append("unsupported: " + ", ".join(unsupported))
        super().__init__("task-lease arguments " + "; ".join(parts))

    def recovery(self, args: argparse.Namespace, *, registry_path: Path,
                 runtime_root_arg: str | None) -> dict[str, object]:
        route = loopx_cli_argv()
        cli_args = [*route[1:], *cli_option_args("--registry", registry_path), "--format", "json"]
        if runtime_root_arg is not None:
            cli_args.extend(cli_option_args("--runtime-root", runtime_root_arg))
        action = args.task_lease_command
        cli_args.extend(["task-lease", action, *cli_option_args("--goal-id", args.goal_id),
                         *cli_option_args("--todo-id", args.todo_id)])
        for flag, field in LEASE_OPTION_FIELDS:
            value = getattr(args, field, None)
            if field not in LEASE_ACTION_FIELDS[action] or not _present(value):
                continue
            if value is True:
                cli_args.append(flag)
            else:
                for item in value if isinstance(value, list) else [value]:
                    cli_args.extend(cli_option_args(flag, item))
        return {
            "command": shlex.join([*route, "task-lease", action]), "cli_args": cli_args,
            "requires_flags": self.missing, "remove_flags": self.unsupported,
            "reason": "Review removed flags and supply missing values, then retry. "
                      "Identities and CAS are preserved; canonical lease checks still apply. "
                      "This repair is not admission or permission to execute work.",
        }


def validate_task_lease_arguments(args: argparse.Namespace) -> None:
    action = args.task_lease_command
    required = set() if action == "inspect" else set(_IDENTITY_FIELDS)
    if action in {"renew", "transfer", "release"}:
        required.add("expected_version")
    if action == "transfer":
        required.update({"new_owner", "new_idempotency_key"})
    missing = [flag for flag, field in LEASE_OPTION_FIELDS
               if field in required and not _present(getattr(args, field, None))]
    unsupported = [flag for flag, field in LEASE_OPTION_FIELDS
                   if field not in LEASE_ACTION_FIELDS[action]
                   and _supplied(getattr(args, field, None))]
    if missing or unsupported:
        raise TaskLeaseArgumentError(missing=missing, unsupported=unsupported)
