from __future__ import annotations

import argparse
from importlib import import_module
import json
import os
import stat
import sys
from datetime import datetime, timezone
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "load_registry": ("...history", "load_registry"),
    "find_registry_goal": ("...materials", "find_registry_goal"),
    "goal_repo": ("...materials", "goal_repo"),
    "validate_goal_id_path_segment": ("...paths", "validate_goal_id_path_segment"),
    "SettlementIdentity": ("...control_plane.quota.effect_program", "SettlementIdentity"),
    "replan_obligation_id_from_packet": (
        "...control_plane.work_items.autonomous_replan_obligation",
        "replan_obligation_id_from_packet",
    ),
    "resolve_reward_memory_experiment": (
        "..reward_memory.experiment",
        "resolve_reward_memory_experiment",
    ),
    "AGENT_TURN_RECALL_SCHEMA_VERSION": (".core", "AGENT_TURN_RECALL_SCHEMA_VERSION"),
    "build_agent_turn_recall_preview": (".core", "build_agent_turn_recall_preview"),
    "build_agent_turn_situation": (".core", "build_agent_turn_situation"),
    "run_agent_turn_recall": (".core", "run_agent_turn_recall"),
    "AGENT_TURN_RECALL_RECEIPT_SCHEMA_VERSION": (
        ".runtime",
        "AGENT_TURN_RECALL_RECEIPT_SCHEMA_VERSION",
    ),
    "agent_turn_recall_receipt_path": (".runtime", "agent_turn_recall_receipt_path"),
    "deduplicated_agent_turn_recall_payload": (
        ".runtime",
        "deduplicated_agent_turn_recall_payload",
    ),
    "load_agent_turn_recall_receipt": (".runtime", "load_agent_turn_recall_receipt"),
    "resolve_reward_memory_turn_session_ref": (
        ".runtime",
        "resolve_reward_memory_turn_session_ref",
    ),
    "reward_memory_turn_identity_scope": (".runtime", "reward_memory_turn_identity_scope"),
    "reward_memory_turn_read_authority_checkpoints": (
        ".runtime",
        "reward_memory_turn_read_authority_checkpoints",
    ),
    "write_agent_turn_recall_receipt": (".runtime", "write_agent_turn_recall_receipt"),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    value = getattr(import_module(module_name, __package__), attr_name)
    globals()[name] = value
    return value


def _lazy(name: str) -> Any:
    return globals()[name] if name in globals() else __getattr__(name)


MAX_QUOTA_DECISION_BYTES = 16 * 1024 * 1024


def _mapping(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _require_identifier(value: object, *, flag: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must be non-empty")
    if "\x00" in value or "\n" in value or "\r" in value:
        raise ValueError(f"{flag} must not contain control characters")
    if value != value.strip():
        raise ValueError(f"{flag} must not have leading or trailing whitespace")
    return value


def _validate_goal_id(value: object) -> str:
    return _lazy("validate_goal_id_path_segment")(_require_identifier(value, flag="--goal-id"))


def _stat_symlink_or_entry(path: Path, *, broken_message: str, access_message: str) -> os.stat_result | None:
    try:
        lstat_info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(access_message) from exc
    if not stat.S_ISLNK(lstat_info.st_mode):
        return lstat_info
    try:
        return path.stat()
    except OSError as exc:
        raise ValueError(broken_message) from exc


def _validate_file_path(
    raw_value: object,
    *,
    flag: str,
    allow_stdin: bool = False,
) -> Path | None:
    if not isinstance(raw_value, str) or not raw_value.strip():
        suffix = " or -" if allow_stdin else ""
        raise ValueError(f"{flag} must be a non-empty file path{suffix}")
    if "\x00" in raw_value or "\n" in raw_value or "\r" in raw_value:
        raise ValueError(f"{flag} must not contain control characters")
    if allow_stdin and raw_value == "-":
        return None
    try:
        expanded = Path(raw_value).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be resolved") from exc
    for parent in expanded.parents:
        parent_stat = _stat_symlink_or_entry(
            parent,
            broken_message=f"{flag} parent path must not be a broken symlink",
            access_message=f"{flag} parent path is not accessible",
        )
        if parent_stat is not None and not stat.S_ISDIR(parent_stat.st_mode):
            raise ValueError(f"{flag} parent path must be a directory")
    target_stat = _stat_symlink_or_entry(
        expanded,
        broken_message=f"{flag} must not be a broken symlink",
        access_message=f"{flag} is not accessible",
    )
    if target_stat is not None:
        if stat.S_ISDIR(target_stat.st_mode):
            raise ValueError(f"{flag} must be a regular file, not a directory")
        if not stat.S_ISREG(target_stat.st_mode):
            raise ValueError(f"{flag} must be a regular file")
    return expanded


def _read_bounded_regular_file(path: Path, *, max_bytes: int) -> bytes:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(path, flags)
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError("--quota-decision-json must be a regular file")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > max_bytes:
        raise ValueError("quota decision exceeds maximum supported size")
    return raw


def _render(payload: dict[str, object]) -> str:
    lines = ["# Agent Turn Recall", ""]
    for key in (
        "status",
        "reason_code",
        "goal_id",
        "agent_id",
        "surface_id",
        "provider_call_count",
        "error",
    ):
        if payload.get(key) is not None:
            lines.append(f"- {key}: `{payload[key]}`")
    context = payload.get("context")
    guidance = context.get("guidance") if isinstance(context, Mapping) else None
    if isinstance(guidance, list):
        lines.append(f"- guidance_count: `{len(guidance)}`")
    return "\n".join(lines) + "\n"


def _runtime_unavailable_payload(goal_id: str, agent_id: str) -> dict[str, Any]:
    return {
        "ok": False,
        "schema_version": _lazy("AGENT_TURN_RECALL_SCHEMA_VERSION"),
        "status": "runtime_unavailable",
        "reason_code": "automatic_recall_runtime_failed",
        "goal_id": goal_id,
        "agent_id": agent_id,
        "provider_call_count": 0,
        "grants_new_action_authority": False,
        "quota_spend_performed": False,
        "external_writes_performed": False,
        "suppress_external_sinks": True,
    }


def register_agent_turn_recall_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "agent-turn-recall",
        help="Recall scoped memory from the current autonomous Goal/Todo situation.",
    )
    add_subcommand_format(parser)
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument("--turn-instance-id", required=True)
    parser.add_argument(
        "--quota-decision-json",
        required=True,
        help="Exact quota should-run JSON path, or - for stdin.",
    )
    parser.add_argument("--session-ref")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Run the configured provider and write one ignored same-turn receipt.",
    )
    parser.add_argument(
        "--force-refresh",
        action="store_true",
        help="Ignore a matching same-turn receipt and query the provider again.",
    )


def _goal_repo(registry_path: Path, goal_id: str) -> Path:
    try:
        registry = _lazy("load_registry")(registry_path)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RuntimeError) as exc:
        raise ValueError("registry must be readable JSON") from exc
    goal = _lazy("find_registry_goal")(registry, goal_id)
    resolved = _lazy("goal_repo")(goal) if goal else None
    if resolved is None:
        raise ValueError(f"goal `{goal_id}` repository is unavailable")
    try:
        repo = Path(resolved).expanduser()
        is_dir = repo.is_dir()
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(f"goal `{goal_id}` repository is unavailable") from exc
    if not is_dir:
        raise ValueError(f"goal `{goal_id}` repository is unavailable")
    return repo


def _receipt_path(repo: Path, goal_id: str, agent_id: str) -> Path:
    return _lazy("agent_turn_recall_receipt_path")(
        repo,
        goal_id=goal_id,
        agent_id=agent_id,
    )


def _quota_decision(path_value: str) -> dict[str, Any]:
    expanded = _validate_file_path(
        path_value,
        flag="--quota-decision-json",
        allow_stdin=True,
    )
    try:
        if expanded is None:
            raw_text = sys.stdin.read(MAX_QUOTA_DECISION_BYTES + 1)
            if len(raw_text.encode("utf-8")) > MAX_QUOTA_DECISION_BYTES:
                raise ValueError("quota decision exceeds maximum supported size")
            payload = json.loads(raw_text.removeprefix("\ufeff"))
        else:
            raw_bytes = _read_bounded_regular_file(
                expanded,
                max_bytes=MAX_QUOTA_DECISION_BYTES,
            )
            payload = json.loads(raw_bytes.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("quota decision must be readable JSON") from exc
    if not isinstance(payload, dict) or payload.get("mode") != "should-run":
        raise ValueError("quota decision must be one quota should-run object")
    return payload


def _validate_quota_identity(
    quota_decision: Mapping[str, Any],
    *,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str,
) -> None:
    if quota_decision.get("goal_id") != goal_id:
        raise ValueError("quota decision goal_id does not match --goal-id")
    decision_agent = _mapping(quota_decision.get("agent_identity")).get("agent_id")
    if decision_agent != agent_id:
        raise ValueError("quota decision agent_id does not match --agent-id")
    receipt = _mapping(quota_decision.get("heartbeat_receipt"))
    if receipt.get("turn_instance_id") != turn_instance_id:
        raise ValueError(
            "quota decision turn_instance_id does not match --turn-instance-id"
        )
    if receipt.get("status") not in {"committed", "replayed", "upgraded"}:
        raise ValueError("quota decision heartbeat receipt is not committed")
    binding = receipt.get("settlement_identity")
    if binding is None and receipt.get("status") != "upgraded":
        return
    settlement_identity_cls = _lazy("SettlementIdentity")
    try:
        identity = settlement_identity_cls.from_runtime_payload(binding)
    except RuntimeError:
        raise ValueError("quota decision settlement identity is invalid") from None
    if (
        identity.goal_id != goal_id
        or identity.agent_id != agent_id
        or identity.turn_instance_id != turn_instance_id
    ):
        raise ValueError("quota decision settlement identity does not match this turn")
    if identity.todo_id:
        if identity.todo_id != _mapping(quota_decision.get("selected_todo")).get("todo_id"):
            raise ValueError("quota decision settlement identity does not match selected Todo")
    elif identity.replan_obligation_id != _lazy("replan_obligation_id_from_packet")(
        quota_decision.get("autonomous_replan_obligation")
    ):
        raise ValueError("quota decision settlement identity does not match replan obligation")
    expected = settlement_identity_cls(
        goal_id=goal_id,
        agent_id=agent_id,
        todo_id=identity.todo_id,
        turn_instance_id=turn_instance_id,
        replan_obligation_id=identity.replan_obligation_id,
    )
    if identity.effect_id != expected.effect_id:
        raise ValueError("quota decision settlement effect identity is invalid")


def _load_receipt(path: Path) -> dict[str, Any] | None:
    return _lazy("load_agent_turn_recall_receipt")(path)


def _write_receipt(path: Path, payload: Mapping[str, Any]) -> None:
    _lazy("write_agent_turn_recall_receipt")(path, payload)


def _identity_scope(config: Mapping[str, Any]) -> dict[str, str | None]:
    return _lazy("reward_memory_turn_identity_scope")(config)


def _resolve_session_ref(
    identity: Mapping[str, str | None], requested: str | None
) -> str | None:
    return _lazy("resolve_reward_memory_turn_session_ref")(identity, requested)


def _read_authority_checkpoints(
    config: Mapping[str, Any], goal_id: str
) -> dict[str, dict[str, Any]]:
    return _lazy("reward_memory_turn_read_authority_checkpoints")(config, goal_id)


def _deduplicated_payload(
    receipt: Mapping[str, Any],
    *,
    goal_id: str,
    agent_id: str,
    situation: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    return _lazy("deduplicated_agent_turn_recall_payload")(
        receipt,
        goal_id=goal_id,
        agent_id=agent_id,
        situation=situation,
    )


def handle_agent_turn_recall_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    output_format: Callable[..., str],
    print_payload: Callable[..., None],
) -> int | None:
    if args.command != "agent-turn-recall":
        return None
    try:
        goal_id = _validate_goal_id(args.goal_id)
        agent_id = _require_identifier(args.agent_id, flag="--agent-id")
        turn_instance_id = _require_identifier(
            args.turn_instance_id,
            flag="--turn-instance-id",
        )
        _validate_file_path(
            args.quota_decision_json,
            flag="--quota-decision-json",
            allow_stdin=True,
        )
        session_ref = (
            _require_identifier(args.session_ref, flag="--session-ref")
            if args.session_ref is not None
            else None
        )
        validated_registry = _validate_file_path(
            str(registry_path),
            flag="--registry",
        )
        assert validated_registry is not None
        goal_repo = _goal_repo(validated_registry, goal_id)
        experiment_status, config = _lazy("resolve_reward_memory_experiment")(
            registry_path=validated_registry,
            goal_id=goal_id,
            agent_id=agent_id,
        )
        if config is None:
            payload: dict[str, Any] = {
                "ok": True,
                "schema_version": _lazy("AGENT_TURN_RECALL_SCHEMA_VERSION"),
                "status": str(experiment_status.get("status") or "not_available"),
                "reason_code": experiment_status.get("reason_code"),
                "goal_id": goal_id,
                "agent_id": agent_id,
                "experiment": experiment_status,
                "provider_call_count": 0,
                "grants_new_action_authority": False,
                "quota_spend_performed": False,
                "external_writes_performed": False,
                "suppress_external_sinks": True,
            }
        else:
            identity = _identity_scope(config)
            quota_decision = _quota_decision(args.quota_decision_json)
            try:
                _validate_quota_identity(
                    quota_decision,
                    goal_id=goal_id,
                    agent_id=agent_id,
                    turn_instance_id=turn_instance_id,
                )
            except RuntimeError:
                payload = _runtime_unavailable_payload(goal_id, agent_id)
                print_payload(payload, output_format(args), _render)
                return 2
            situation = _lazy("build_agent_turn_situation")(
                quota_decision,
                goal_id=goal_id,
                agent_id=agent_id,
                turn_instance_id=turn_instance_id,
                workspace_ref=str(identity["workspace_ref"] or ""),
                project_ref=str(identity["project_ref"] or ""),
                user_ref=identity["user_ref"],
                session_ref=_resolve_session_ref(identity, session_ref),
            )
            receipt_path = _receipt_path(goal_repo, goal_id, agent_id)
            previous = None if args.force_refresh else _load_receipt(receipt_path)
            deduplicated = (
                _deduplicated_payload(
                    previous,
                    goal_id=goal_id,
                    agent_id=agent_id,
                    situation=situation,
                )
                if previous
                and previous.get("turn_recall_id") == situation["turn_recall_id"]
                and previous.get("binding_revision") == experiment_status.get("binding_revision")
                else None
            )
            if deduplicated is not None:
                payload = deduplicated
            elif not args.execute:
                payload = _lazy("build_agent_turn_recall_preview")(situation) | {
                    "goal_id": goal_id,
                    "agent_id": agent_id,
                    "experiment": experiment_status,
                }
            else:
                try:
                    read_checkpoints = _read_authority_checkpoints(config, goal_id)
                except RuntimeError:
                    # This failure precedes the provider; do not fabricate a
                    # zero-call receipt for errors after recall has begun.
                    payload = _runtime_unavailable_payload(goal_id, agent_id)
                    print_payload(payload, output_format(args), _render)
                    return 2
                payload = _lazy("run_agent_turn_recall")(
                    config,
                    situation,
                    observed_at=datetime.now(timezone.utc).isoformat(),
                    read_authority_checkpoints=read_checkpoints,
                ) | {
                    "goal_id": goal_id,
                    "agent_id": agent_id,
                    "experiment": experiment_status,
                }
                if payload.get("status") in {"applied", "not_available"}:
                    _write_receipt(
                        receipt_path,
                        {
                            "schema_version": _lazy("AGENT_TURN_RECALL_RECEIPT_SCHEMA_VERSION"),
                            "goal_id": goal_id,
                            "agent_id": agent_id,
                            "turn_recall_id": payload.get("turn_recall_id"),
                            "situation_fingerprint": payload.get(
                                "situation_fingerprint"
                            ),
                            "source_status": payload.get("status"),
                            "context": payload.get("context"),
                            **({"binding_revision": experiment_status["binding_revision"]} if experiment_status.get("binding_revision") else {}),
                        },
                    )
                    payload["same_turn_receipt_written"] = True
    except (OSError, TypeError, ValueError) as exc:
        error_message = (
            "agent turn recall filesystem operation failed"
            if isinstance(exc, OSError)
            else str(exc)
        )
        payload = {
            "ok": False,
            "schema_version": _lazy("AGENT_TURN_RECALL_SCHEMA_VERSION"),
            "status": "invalid_request",
            "goal_id": args.goal_id,
            "agent_id": args.agent_id,
            "error": error_message,
            "provider_call_count": 0,
            "grants_new_action_authority": False,
            "quota_spend_performed": False,
            "external_writes_performed": False,
            "suppress_external_sinks": True,
        }
    print_payload(payload, output_format(args), _render)
    return 0 if payload.get("ok") else 2
