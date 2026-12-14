"""CLI argument and path validation helpers for `loopx worker-bridge`."""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ..attached_session import load_attached_session_registry
from ..paths import registry_project_root, resolve_runtime_root, validate_goal_id_path_segment


def require_non_blank_text(value: str | None, flag: str) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    if not stripped:
        raise ValueError(f"{flag} must not be empty or whitespace-only")
    return stripped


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


def require_file_candidate(path: Path, label: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{label} must not be a broken symlink")
    if path.exists() and path.is_dir():
        raise ValueError(f"{label} must be a file, not a directory")
    require_directory_candidate(path.parent, f"{label} parent")
    return path


def _validate_attached_session_command_flags(args: argparse.Namespace) -> Path | str | None:
    command = args.worker_bridge_command
    if command == "attached-session-list":
        if getattr(args, "goal_id", None) is not None:
            goal_id = require_non_blank_text(args.goal_id, "--goal-id")
            assert goal_id is not None
            validate_goal_id_path_segment(goal_id)
        if getattr(args, "agent_id", None) is not None:
            require_non_blank_text(args.agent_id, "--agent-id")
        return None
    if command == "attached-session-bind":
        goal_id = require_non_blank_text(args.goal_id, "--goal-id")
        assert goal_id is not None
        validate_goal_id_path_segment(goal_id)
        for attr, flag in (
            ("agent_id", "--agent-id"),
            ("host_surface", "--host-surface"),
            ("host_session_id", "--host-session-id"),
            ("executor_endpoint_id", "--executor-endpoint-id"),
            ("channel_id", "--channel-id"),
        ):
            raw = getattr(args, attr, None)
            if raw is not None:
                require_non_blank_text(raw, flag)
        return None
    if command == "attached-session-claim":
        for attr, flag in (
            ("session_id", "--session-id"),
            ("host_surface", "--host-surface"),
            ("host_session_id", "--host-session-id"),
            ("claim_id", "--claim-id"),
        ):
            require_non_blank_text(getattr(args, attr, None), flag)
        return None
    for attr, flag in (
        ("session_id", "--session-id"),
        ("turn_id", "--turn-id"),
        ("host_surface", "--host-surface"),
        ("host_session_id", "--host-session-id"),
        ("claim_id", "--claim-id"),
        ("completion_id", "--completion-id"),
    ):
        require_non_blank_text(getattr(args, attr, None), flag)
    raw_response = getattr(args, "response_json", None)
    if str(raw_response) == "-":
        return "-"
    expanded_response = expand_non_blank_path(raw_response, "--response-json")
    assert expanded_response is not None
    return require_file_candidate(expanded_response, "--response-json")


def resolve_attached_session_context(
    args: argparse.Namespace,
    *,
    registry_path: Path | None,
) -> tuple[Path, dict[str, Any], Path, Path | str | None]:
    raw_registry = getattr(args, "registry", None)
    if raw_registry is not None and not str(raw_registry).strip():
        raise ValueError("--registry must not be empty or whitespace-only")
    effective_registry = expand_non_blank_path(
        registry_path if registry_path is not None else raw_registry,
        "--registry",
    )
    assert effective_registry is not None
    require_file_candidate(effective_registry, "--registry")
    response_source = _validate_attached_session_command_flags(args)
    registry = load_attached_session_registry(effective_registry)

    raw_runtime_root = getattr(args, "runtime_root", None)
    validated_runtime_override: str | None = None
    if raw_runtime_root is not None:
        expanded_rt = expand_non_blank_path(raw_runtime_root, "--runtime-root")
        assert expanded_rt is not None
        anchored_rt = (
            expanded_rt
            if expanded_rt.is_absolute()
            else registry_project_root(effective_registry) / expanded_rt
        )
        require_directory_candidate(anchored_rt, "--runtime-root")
        validated_runtime_override = str(anchored_rt)
    elif (
        "common_runtime_root" in registry
        and registry["common_runtime_root"] is not None
    ):
        raw_common = registry["common_runtime_root"]
        if not isinstance(raw_common, str) or not raw_common.strip():
            raise ValueError("common_runtime_root must be a non-empty string")
        expanded_common = expand_non_blank_path(raw_common, "common_runtime_root")
        assert expanded_common is not None
        anchored_common = (
            expanded_common
            if expanded_common.is_absolute()
            else registry_project_root(effective_registry) / expanded_common
        )
        require_directory_candidate(anchored_common, "common_runtime_root")

    runtime_root = resolve_runtime_root(
        registry,
        validated_runtime_override,
        registry_path=effective_registry,
    )
    return effective_registry, registry, runtime_root, response_source


def validate_non_attached_worker_bridge_inputs(args: argparse.Namespace) -> dict[str, Any]:
    command = args.worker_bridge_command
    if command == "contract":
        for attr, flag in (
            ("project_root", "--project-root"),
            ("worker_bridge_runtime_root", "--runtime-root"),
            ("python_bin", "--python-bin"),
            ("module", "--module"),
            ("scan_path", "--scan-path"),
            ("counter_trace_json", "--counter-trace-json"),
            ("classification", "--classification"),
        ):
            raw = getattr(args, attr, None)
            if raw is not None:
                require_non_blank_text(raw, flag)
        return {}
    if command == "active-user-contract":
        for attr, flag in (
            ("project_root", "--project-root"),
            ("active_user_runtime_root", "--runtime-root"),
            ("python_bin", "--python-bin"),
            ("module", "--module"),
            ("feed_jsonl", "--feed-jsonl"),
            ("observation_json", "--observation-json"),
            ("counter_trace_json", "--counter-trace-json"),
            ("classification", "--classification"),
        ):
            require_non_blank_text(getattr(args, attr, None), flag)
        return {}
    if command == "active-user-codex-simulator-contract":
        for attr, flag in (
            ("project_root", "--project-root"),
            ("python_bin", "--python-bin"),
            ("module", "--module"),
            ("codex_bin", "--codex-bin"),
            ("context_dir", "--context-dir"),
            ("prompt_json", "--prompt-json"),
            ("simulator_output_json", "--simulator-output-json"),
            ("simulator_output_schema_json", "--simulator-output-schema-json"),
            ("feed_jsonl", "--feed-jsonl"),
        ):
            require_non_blank_text(getattr(args, attr, None), flag)
        return {}
    if command == "active-user-intervention":
        for attr, flag in (
            ("message", "--message"),
            ("trigger", "--trigger"),
            ("channel", "--channel"),
        ):
            require_non_blank_text(getattr(args, attr, None), flag)
        return {}
    if command == "active-user-simulator-output":
        raw_sim = getattr(args, "simulator_output_json", None)
        if str(raw_sim) == "-":
            return {"simulator_output_source": "-"}
        expanded_sim = expand_non_blank_path(raw_sim, "--simulator-output-json")
        assert expanded_sim is not None
        return {
            "simulator_output_source": require_file_candidate(
                expanded_sim, "--simulator-output-json"
            )
        }
    # active-user-observe
    expanded_feed = expand_non_blank_path(args.feed_jsonl, "--feed-jsonl")
    assert expanded_feed is not None
    feed_path = require_file_candidate(expanded_feed, "--feed-jsonl")
    if int(args.worker_start_seq) < 0:
        raise ValueError("--worker-start-seq must be a non-negative integer")
    observation_path: Path | None = None
    if getattr(args, "observation_json", None) is not None:
        expanded_obs = expand_non_blank_path(args.observation_json, "--observation-json")
        assert expanded_obs is not None
        observation_path = require_file_candidate(expanded_obs, "--observation-json")
    counter_trace_path: Path | None = None
    if getattr(args, "counter_trace_json", None) is not None:
        expanded_trace = expand_non_blank_path(
            args.counter_trace_json, "--counter-trace-json"
        )
        assert expanded_trace is not None
        counter_trace_path = require_file_candidate(expanded_trace, "--counter-trace-json")
    goal_id = require_non_blank_text(args.goal_id, "--goal-id")
    assert goal_id is not None
    validate_goal_id_path_segment(goal_id)
    require_non_blank_text(args.bridge_mode, "--bridge-mode")
    require_non_blank_text(args.classification, "--classification")
    return {
        "feed_path": feed_path,
        "observation_path": observation_path,
        "counter_trace_path": counter_trace_path,
    }
