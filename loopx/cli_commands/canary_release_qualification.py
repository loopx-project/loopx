from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path

from ..control_plane.runtime.public_safety import public_safe_compact_text


def _expand_qualification_path(raw: str | Path, flag_name: str) -> Path:
    if isinstance(raw, str):
        if not raw.strip():
            raise ValueError(f"{flag_name} must not be empty")
        candidate = Path(raw)
    else:
        candidate = raw
    try:
        return candidate.expanduser()
    except RuntimeError as exc:
        raise ValueError(
            f"{flag_name} home directory could not be expanded"
        ) from exc


def register_canary_release_qualification_command(
    canary_subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = canary_subparsers.add_parser(
        "release-qualification",
        help=(
            "Validate exact-commit deterministic, canary, full-public, install, "
            "boundary, and live-model receipts without executing or publishing."
        ),
    )
    add_subcommand_format(parser)
    parser.add_argument(
        "--manifest-json",
        required=True,
        type=str,
        help="Path to an exact_release_commit_qualification_manifest_v0 JSON object.",
    )
    parser.add_argument(
        "--repo-root",
        type=str,
        default=".",
        help=(
            "Clean Git checkout whose HEAD, tree, package version, and tag must match "
            "every receipt. Defaults to the current directory."
        ),
    )
    parser.add_argument(
        "--evaluations-dir",
        type=str,
        default=None,
        help=(
            "Optional release evaluation ledger directory (e.g. docs/product/releases/evaluations) "
            "to run the deterministic a/b/c evaluation gate alongside receipt checks."
        ),
    )
    parser.add_argument(
        "--prior-stable-version",
        type=str,
        default=None,
        help="Optional prior stable SemVer (e.g. 2.3.0) for Major/Minor/Patch transition gating.",
    )
    parser.add_argument(
        "--evaluation-json",
        type=str,
        default=None,
        help="Optional explicit candidate release evaluation JSON overriding evaluations-dir lookup.",
    )
    parser.add_argument(
        "--verify-git-tags",
        action="store_true",
        help="Verify evaluation tag commit/tree bindings against the Git repository.",
    )


def build_canary_release_qualification_payload(args: argparse.Namespace) -> dict[str, object]:
    from ..control_plane.testing.release_commit_qualification import (
        EXACT_RELEASE_COMMIT_RECEIPT_SCHEMA_VERSION,
        build_exact_release_commit_qualification,
        collect_release_source_identity,
    )

    try:
        manifest_path = _expand_qualification_path(
            args.manifest_json, "--manifest-json"
        )
        repo_root = _expand_qualification_path(args.repo_root, "--repo-root")
        for candidate in (repo_root, *repo_root.parents):
            if (candidate.is_symlink() and not candidate.is_dir()) or (
                candidate.exists() and not candidate.is_dir()
            ):
                raise ValueError("--repo-root must be a directory")
        raw_prior_stable_version = getattr(args, "prior_stable_version", None)
        prior_stable_version: str | None = None
        if raw_prior_stable_version is not None:
            prior_stable_version = str(raw_prior_stable_version).strip()
            if not prior_stable_version:
                raise ValueError("--prior-stable-version must not be empty")
        evaluations_dir = (
            _expand_qualification_path(args.evaluations_dir, "--evaluations-dir")
            if getattr(args, "evaluations_dir", None) is not None
            else None
        )
        evaluation_json = (
            _expand_qualification_path(args.evaluation_json, "--evaluation-json")
            if getattr(args, "evaluation_json", None) is not None
            else None
        )
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("--manifest-json must contain a JSON object")
        payload = build_exact_release_commit_qualification(
            raw,
            observed_source=collect_release_source_identity(repo_root),
            evaluations_dir=evaluations_dir,
            prior_stable_version=prior_stable_version,
            evaluation_json=evaluation_json,
            repo_root=repo_root if evaluations_dir is not None else None,
            verify_git_tags=bool(getattr(args, "verify_git_tags", False)),
        )
        payload["ok"] = payload.get("ready_for_release") is True
        return payload
    except (json.JSONDecodeError, OSError, UnicodeError, ValueError, RuntimeError) as exc:
        if isinstance(exc, json.JSONDecodeError):
            error = "manifest_invalid_json"
        elif isinstance(exc, UnicodeError):
            error = "manifest_invalid_utf8"
        elif isinstance(exc, OSError):
            error = "manifest_unreadable"
        else:
            error = public_safe_compact_text(str(exc), limit=220) or "manifest_invalid"
        return {
            "ok": False,
            "schema_version": EXACT_RELEASE_COMMIT_RECEIPT_SCHEMA_VERSION,
            "ready_for_release": False,
            "decision": "invalid_input",
            "automatic_release_promotion_allowed": False,
            "error": error,
            "read_boundary": {
                "manifest_only": True,
                "checks_executed": False,
                "model_api_invoked": False,
                "release_mutation_invoked": False,
                "raw_logs_retained": False,
                "raw_model_material_retained": False,
                "local_paths_recorded": False,
            },
        }
